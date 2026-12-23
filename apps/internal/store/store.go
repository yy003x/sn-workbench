// Package store 是 SQLite 存储：嵌入的迁移脚本、各表的读写、写入串行化。
//
// 读写分开两个连接池：写入只有一个连接，所有写操作经 DB.Write 在同一个连接上串行执行
// （BEGIN IMMEDIATE）；读取走另一个只读连接池。WAL 模式下读写互不阻塞。
//
// 事件只能经 events.Bus 写入（它调用 Tx.AppendEvents），这样推送顺序才和 seq 一致。
package store

import (
	"context"
	"database/sql"
	"embed"
	"errors"
	"fmt"
	"io/fs"
	"net/url"
	"os"
	"path"
	"sort"
	"strconv"
	"strings"
	"time"

	_ "modernc.org/sqlite" // 注册 database/sql 驱动 "sqlite"
)

//go:embed migrations/*.sql
var migrationFS embed.FS

// ErrNotFound 表示要找的行不存在。
var ErrNotFound = errors.New("not found")

// DB 是打开的数据库。嵌入的 Reader 走只读连接池。
type DB struct {
	Reader
	path string
	r, w *sql.DB
}

// Open 打开（必要时创建）数据库文件并执行迁移。新文件以 0600 创建。
func Open(ctx context.Context, path string) (*DB, error) {
	if err := createFile(path); err != nil {
		return nil, err
	}
	w, err := sql.Open("sqlite", dsn(path, "_pragma=journal_mode(WAL)", "_pragma=synchronous(NORMAL)", "_txlock=immediate"))
	if err != nil {
		return nil, err
	}
	// 只有一个写连接：database/sql 在这个连接上排队，写操作因此串行。
	w.SetMaxOpenConns(1)
	w.SetMaxIdleConns(1)
	w.SetConnMaxLifetime(0)
	w.SetConnMaxIdleTime(0)
	if err := w.PingContext(ctx); err != nil {
		w.Close()
		return nil, fmt.Errorf("打开数据库 %s 失败：%w", path, err)
	}
	if err := migrate(ctx, w); err != nil {
		w.Close()
		return nil, err
	}
	r, err := sql.Open("sqlite", dsn(path, "_pragma=query_only(1)"))
	if err != nil {
		w.Close()
		return nil, err
	}
	r.SetMaxOpenConns(8)
	r.SetMaxIdleConns(4)
	if err := r.PingContext(ctx); err != nil {
		w.Close()
		r.Close()
		return nil, err
	}
	return &DB{Reader: Reader{q: r}, path: path, r: r, w: w}, nil
}

// OpenReadOnly 打开一个已存在的数据库，只读、不迁移；给 status 之类的命令用。
func OpenReadOnly(ctx context.Context, path string) (*DB, error) {
	if _, err := os.Stat(path); err != nil {
		return nil, err
	}
	r, err := sql.Open("sqlite", dsn(path, "_pragma=query_only(1)"))
	if err != nil {
		return nil, err
	}
	r.SetMaxOpenConns(2)
	if err := r.PingContext(ctx); err != nil {
		r.Close()
		return nil, err
	}
	return &DB{Reader: Reader{q: r}, path: path, r: r}, nil
}

// Path 返回数据库文件的路径。
func (d *DB) Path() string { return d.path }

// Close 关闭两个连接池。
func (d *DB) Close() error {
	var errs []error
	if d.r != nil {
		errs = append(errs, d.r.Close())
	}
	if d.w != nil {
		errs = append(errs, d.w.Close())
	}
	return errors.Join(errs...)
}

// Write 在写连接上开启一个事务（BEGIN IMMEDIATE），fn 返回 nil 时提交，否则回滚。
// 写操作因此在 store 内部串行。不要在 fn 里等待别的写操作（包括 events.Bus 的同步发布），否则会死锁。
func (d *DB) Write(ctx context.Context, fn func(tx *Tx) error) error {
	if d.w == nil {
		return errors.New("数据库以只读方式打开")
	}
	sqlTx, err := d.w.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	tx := &Tx{Reader: Reader{q: sqlTx}, tx: sqlTx}
	if err := fn(tx); err != nil {
		if rerr := sqlTx.Rollback(); rerr != nil && !errors.Is(rerr, sql.ErrTxDone) {
			return errors.Join(err, rerr)
		}
		return err
	}
	return sqlTx.Commit()
}

// Reader 是只读查询；DB 和 Tx 都嵌入它。
type Reader struct {
	q querier
}

// Tx 是一个写事务，只在 DB.Write 的回调里有效。
type Tx struct {
	Reader
	tx *sql.Tx
}

type querier interface {
	ExecContext(ctx context.Context, query string, args ...any) (sql.Result, error)
	QueryContext(ctx context.Context, query string, args ...any) (*sql.Rows, error)
	QueryRowContext(ctx context.Context, query string, args ...any) *sql.Row
}

// dsn 拼出 modernc.org/sqlite 的连接串。路径用 file: URI 并做转义，所以可以含任意字符。
func dsn(p string, params ...string) string {
	base := []string{"_pragma=busy_timeout(5000)", "_pragma=foreign_keys(1)"}
	u := url.URL{Scheme: "file", Path: p}
	return "file:" + strings.TrimPrefix(u.String(), "file:") + "?" + strings.Join(append(base, params...), "&")
}

func createFile(p string) error {
	f, err := os.OpenFile(p, os.O_RDWR|os.O_CREATE, 0o600)
	if err != nil {
		return fmt.Errorf("创建数据库文件 %s 失败：%w", p, err)
	}
	return f.Close()
}

// migration 是一个嵌入的迁移脚本，version 来自文件名前缀（0001_init.sql → 1）。
type migration struct {
	version int
	name    string
	sql     string
}

func loadMigrations() ([]migration, error) {
	entries, err := fs.ReadDir(migrationFS, "migrations")
	if err != nil {
		return nil, err
	}
	var out []migration
	for _, e := range entries {
		if e.IsDir() || !strings.HasSuffix(e.Name(), ".sql") {
			continue
		}
		prefix, _, ok := strings.Cut(e.Name(), "_")
		v, err := strconv.Atoi(prefix)
		if !ok || err != nil || v <= 0 {
			return nil, fmt.Errorf("迁移脚本 %s 的文件名必须以版本号开头，例如 0001_init.sql", e.Name())
		}
		data, err := migrationFS.ReadFile(path.Join("migrations", e.Name()))
		if err != nil {
			return nil, err
		}
		out = append(out, migration{version: v, name: e.Name(), sql: string(data)})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].version < out[j].version })
	for i, m := range out {
		if m.version != i+1 {
			return nil, fmt.Errorf("迁移脚本的版本号必须从 1 开始连续：%s", m.name)
		}
	}
	return out, nil
}

// SchemaVersion 是本程序内置的最新迁移版本。
func SchemaVersion() int {
	ms, err := loadMigrations()
	if err != nil || len(ms) == 0 {
		return 0
	}
	return ms[len(ms)-1].version
}

// migrate 按 PRAGMA user_version 依次执行还没执行过的迁移，每个迁移和对应的 user_version 在同一个事务里。
func migrate(ctx context.Context, w *sql.DB) error {
	ms, err := loadMigrations()
	if err != nil {
		return err
	}
	var current int
	if err := w.QueryRowContext(ctx, "PRAGMA user_version").Scan(&current); err != nil {
		return err
	}
	if latest := len(ms); current > latest {
		return fmt.Errorf("数据库的结构版本是 %d，本程序只认识到 %d：请使用更新的 sn-workbench", current, latest)
	}
	for _, m := range ms {
		if m.version <= current {
			continue
		}
		tx, err := w.BeginTx(ctx, nil)
		if err != nil {
			return err
		}
		if _, err := tx.ExecContext(ctx, m.sql); err != nil {
			tx.Rollback()
			return fmt.Errorf("执行迁移 %s 失败：%w", m.name, err)
		}
		if _, err := tx.ExecContext(ctx, fmt.Sprintf("PRAGMA user_version = %d", m.version)); err != nil {
			tx.Rollback()
			return err
		}
		if err := tx.Commit(); err != nil {
			return fmt.Errorf("提交迁移 %s 失败：%w", m.name, err)
		}
	}
	return nil
}

// UserVersion 返回数据库当前的 user_version。
func (r Reader) UserVersion(ctx context.Context) (int, error) {
	var v int
	err := r.q.QueryRowContext(ctx, "PRAGMA user_version").Scan(&v)
	return v, err
}

// TimeLayout 是存储时间用的格式：UTC、毫秒定长，字符串顺序就是时间顺序。
const TimeLayout = "2006-01-02T15:04:05.000Z07:00"

// FormatTime 把时间格式化为存储格式；零值返回空字符串。
func FormatTime(t time.Time) string {
	if t.IsZero() {
		return ""
	}
	return t.UTC().Format(TimeLayout)
}

// ParseTime 解析存储格式（兼容任何 RFC 3339 写法）；空字符串返回零值。
func ParseTime(s string) (time.Time, error) {
	if s == "" {
		return time.Time{}, nil
	}
	t, err := time.Parse(time.RFC3339Nano, s)
	if err != nil {
		return time.Time{}, err
	}
	return t.UTC(), nil
}

// Now 返回截到毫秒的当前 UTC 时间，和存储精度一致。
func Now() time.Time { return time.Now().UTC().Truncate(time.Millisecond) }

func nullString(s string) any {
	if s == "" {
		return nil
	}
	return s
}

func nullTime(t time.Time) any {
	if t.IsZero() {
		return nil
	}
	return FormatTime(t)
}

func nullJSON(b []byte) any {
	if len(b) == 0 {
		return nil
	}
	return string(b)
}

// scanner 是 *sql.Row 和 *sql.Rows 的共同接口。
type scanner interface {
	Scan(dest ...any) error
}

func parseTimes(dst []*time.Time, src []sql.NullString) error {
	for i, s := range src {
		t, err := ParseTime(s.String)
		if err != nil {
			return err
		}
		*dst[i] = t
	}
	return nil
}

func notFound(err error) error {
	if errors.Is(err, sql.ErrNoRows) {
		return ErrNotFound
	}
	return err
}

func placeholders(n int) string {
	return strings.TrimSuffix(strings.Repeat("?,", n), ",")
}

func stringArgs(ss []string) []any {
	out := make([]any, len(ss))
	for i, s := range ss {
		out[i] = s
	}
	return out
}
