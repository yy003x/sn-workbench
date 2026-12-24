//go:build unix

package agents

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"time"

	"sn-workbench/apps/internal/acpclient"
	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/store"
	"sn-workbench/apps/internal/supervisor"
)

// 能力探测和进程关闭的时限（执行计划 §10）。
const (
	// ProbeTimeout 是一次探测的时限（initialize 加 session/new）。
	ProbeTimeout = 60 * time.Second
	// CloseStdinGrace 是关闭 stdin 后等执行器自己退出的时间。
	CloseStdinGrace = 3 * time.Second
	// TermGrace 是 SIGTERM 到 SIGKILL 的间隔。
	TermGrace = 5 * time.Second
	// ReprobeMinInterval 是自动重新探测的最小间隔，按缓存里上次探测的时间算。执行器的模型列表会在服务运行期间变化，
	// 校验时取值不在缓存的列表里、或新会话的配置项和缓存不一致时，离上次探测超过这个时间才重新探测。
	ReprobeMinInterval = 5 * time.Minute
)

// CatalogOptions 是 NewCatalog 的参数。
type CatalogOptions struct {
	Config   *config.Config
	Registry *Registry
	Store    *store.DB
	Paths    config.Paths
	// Version 是 initialize 里 clientInfo.version。
	Version string
	Logger  *slog.Logger
	// LookPath 默认 exec.LookPath。
	LookPath LookPath
	// Environ 返回服务自己的环境变量，默认 os.Environ；执行器只拿到其中白名单内的变量。
	Environ func() []string
}

// Catalog 是执行器目录：注册表、可用性检查、进程启动、能力探测和探测缓存（agent_probes 表）。
type Catalog struct {
	cfg      *config.Config
	reg      *Registry
	db       *store.DB
	paths    config.Paths
	version  string
	log      *slog.Logger
	lookPath LookPath
	environ  func() []string

	ctx    context.Context
	cancel context.CancelFunc
	wg     sync.WaitGroup

	mu     sync.Mutex
	probes map[string]*probeCall
	// 只对成功的自动探测去重。失败后保留原缓存，按失败时间限制重试频率。
	noted    map[string]string
	failedAt map[string]time.Time
}

// probeCall 是一次进行中的探测；同一个执行器同时只有一次。
type probeCall struct {
	done chan struct{}
	info *ProbeInfo
	err  error
}

// NewCatalog 创建执行器目录。
func NewCatalog(opts CatalogOptions) *Catalog {
	if opts.Logger == nil {
		opts.Logger = slog.New(slog.DiscardHandler)
	}
	if opts.Environ == nil {
		opts.Environ = os.Environ
	}
	ctx, cancel := context.WithCancel(context.Background())
	return &Catalog{
		cfg:      opts.Config,
		reg:      opts.Registry,
		db:       opts.Store,
		paths:    opts.Paths,
		version:  opts.Version,
		log:      opts.Logger,
		lookPath: opts.LookPath,
		environ:  opts.Environ,
		ctx:      ctx,
		cancel:   cancel,
		probes:   map[string]*probeCall{},
		noted:    map[string]string{},
		failedAt: map[string]time.Time{},
	}
}

// Registry 返回注册表。
func (c *Catalog) Registry() *Registry { return c.reg }

// Spec 按 id 返回执行器条目。
func (c *Catalog) Spec(id string) (Spec, bool) { return c.reg.Get(id) }

// Availability 是执行器的可用性。
type Availability struct {
	Available bool
	// Reason 是不可用的原因。
	Reason string
	// Path 是解析出的可执行文件。
	Path string
}

// Check 检查执行器的命令和 requires 是否都找得到。
func (c *Catalog) Check(spec Spec) Availability {
	path, err := ResolveCommand(c.cfg.RootDir, spec.Command, c.lookPath)
	if err != nil {
		return Availability{Reason: err.Error()}
	}
	if missing := MissingRequires(spec, c.lookPath); len(missing) > 0 {
		return Availability{Reason: "PATH 里找不到依赖的命令：" + strings.Join(missing, "、"), Path: path}
	}
	return Availability{Available: true, Path: path}
}

// Tiers 返回对执行器开放的权限档（按从严到宽的顺序）：注册表里有，full-access 还要求 policy.allow_full_access。
func (c *Catalog) Tiers(spec Spec) []string {
	out := []string{}
	for _, tier := range Tiers {
		if _, ok := spec.Modes[tier]; !ok {
			continue
		}
		if tier == TierFullAccess && !c.cfg.Policy.AllowFullAccess {
			continue
		}
		out = append(out, tier)
	}
	return out
}

// LaunchSpec 描述要启动的执行器进程。
type LaunchSpec struct {
	// Dir 是工作目录（工作区）。
	Dir string
	// StderrLog 不为空时，stderr 追加写入这个文件。
	StderrLog string
	// OnStderr 每读到一行 stderr（已脱敏）调用一次。
	OnStderr func(line string)
}

// ErrUnavailable 表示执行器的命令或 requires 找不到。
var ErrUnavailable = errors.New("执行器不可用")

// Launch 按注册表启动执行器进程：命令按 D12 的顺序查找；环境变量只有 agent_env.allow、env.pass 和 env.set。
func (c *Catalog) Launch(spec Spec, ls LaunchSpec) (*supervisor.Process, error) {
	av := c.Check(spec)
	if !av.Available {
		return nil, fmt.Errorf("%w：%s", ErrUnavailable, av.Reason)
	}
	return supervisor.Start(supervisor.Spec{
		Path:      av.Path,
		Args:      spec.Args,
		Dir:       ls.Dir,
		Env:       c.Env(spec),
		StderrLog: ls.StderrLog,
		OnStderr:  ls.OnStderr,
	})
}

// Env 返回执行器进程的环境变量。
func (c *Catalog) Env(spec Spec) []string {
	return supervisor.BuildEnv(c.environ(), c.cfg.AgentEnv.Allow, spec.Env.Pass, spec.Env.Set)
}

// ProbeInfo 是一次能力探测的结果。
type ProbeInfo struct {
	ProbedAt          time.Time
	Available         bool
	UnavailableReason string
	// Capabilities 为 nil 表示没有探测成功。
	Capabilities  *acpclient.Capabilities
	ConfigOptions []acpclient.ConfigOption
	Modes         []acpclient.Mode
	Error         string
}

// OK 报告探测是否成功拿到了能力。
func (p *ProbeInfo) OK() bool { return p != nil && p.Capabilities != nil }

// Cached 返回库里缓存的探测结果；从没探测过时返回 nil。
func (c *Catalog) Cached(ctx context.Context, id string) (*ProbeInfo, error) {
	row, err := c.db.GetAgentProbe(ctx, id)
	if errors.Is(err, store.ErrNotFound) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return probeFromRow(row), nil
}

// Probe 探测执行器（同一个执行器的探测串行执行：正在探测时等它的结果）。
func (c *Catalog) Probe(ctx context.Context, id string) (*ProbeInfo, error) {
	call, err := c.startProbe(id, nil)
	if err != nil {
		return nil, err
	}
	select {
	case <-call.done:
		return call.info, call.err
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

// startProbe 开始探测执行器并返回这次探测，不等结果；正在探测时返回进行中的那次。
func (c *Catalog) startProbe(id string, signature *string) (*probeCall, error) {
	spec, ok := c.reg.Get(id)
	if !ok {
		return nil, fmt.Errorf("未知的执行器 %q", id)
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	call := c.probes[id]
	if call == nil {
		if signature != nil {
			if last, ok := c.noted[id]; ok && last == *signature {
				return nil, nil
			}
			if time.Since(c.failedAt[id]) < ReprobeMinInterval {
				return nil, nil
			}
			c.log.Info("新会话的配置项和探测缓存不一致，在后台重新探测", "agent", id)
		}
		call = &probeCall{done: make(chan struct{})}
		c.probes[id] = call
		c.wg.Add(1)
		go func() {
			defer c.wg.Done()
			call.info, call.err = c.runProbe(spec, signature != nil)
			c.mu.Lock()
			delete(c.noted, id)
			delete(c.failedAt, id)
			if signature != nil {
				if call.err == nil && call.info.OK() && call.info.Error == "" {
					c.noted[id] = *signature
				} else {
					c.failedAt[id] = time.Now()
					if call.err != nil {
						c.log.Warn("重新探测执行器失败", "agent", id, "err", call.err)
					}
				}
			}
			delete(c.probes, id)
			c.mu.Unlock()
			close(call.done)
		}()
	}
	return call, nil
}

// RefreshIfStale 在缓存的探测结果早于 ReprobeMinInterval（或者没有缓存）时重新探测，返回新结果和 true；
// 缓存还新时不探测，返回 nil 和 false。校验时取值不在缓存的列表里用它：执行器的模型列表可能已经变了。
func (c *Catalog) RefreshIfStale(ctx context.Context, id string) (*ProbeInfo, bool, error) {
	info, err := c.Cached(ctx, id)
	if err != nil {
		return nil, false, err
	}
	if info != nil && time.Since(info.ProbedAt) < ReprobeMinInterval {
		return nil, false, nil
	}
	fresh, err := c.Probe(ctx, id)
	if err != nil {
		return nil, false, err
	}
	return fresh, true, nil
}

// NoteSessionOptions 用新会话 session/new 返回的配置项核对探测缓存。两者不一致（比如执行器的模型列表变了），
// 并且离上次探测超过 ReprobeMinInterval 时，在后台重新探测，不等结果。
// 同样的差异只触发一次：某个工作区的配置项本来就和探测目录不同时，不会反复探测。
func (c *Catalog) NoteSessionOptions(id string, opts []acpclient.ConfigOption) {
	if c.ctx.Err() != nil {
		return
	}
	ctx, cancel := context.WithTimeout(c.ctx, 5*time.Second)
	defer cancel()
	info, err := c.Cached(ctx, id)
	if err != nil {
		c.log.Warn("读取探测缓存失败", "agent", id, "err", err)
		return
	}
	sig := optionsSignature(opts)
	if info.OK() && optionsSignature(info.ConfigOptions) == sig {
		return
	}
	if info != nil && time.Since(info.ProbedAt) < ReprobeMinInterval {
		return
	}
	if _, err := c.startProbe(id, &sig); err != nil {
		c.log.Warn("重新探测执行器失败", "agent", id, "err", err)
	}
}

// optionsSignature 是配置项用于比较的表示：包括每个配置项和它的可选值（含名称和说明），不含当前取值。
func optionsSignature(opts []acpclient.ConfigOption) string {
	if len(opts) == 0 {
		return ""
	}
	norm := make([]acpclient.ConfigOption, len(opts))
	for i, o := range opts {
		o.CurrentValue = ""
		norm[i] = o
	}
	data, _ := json.Marshal(norm)
	return string(data)
}

// EnsureProbed 返回执行器的探测结果：正在探测时等它；没有缓存时现在探测；否则用缓存。
func (c *Catalog) EnsureProbed(ctx context.Context, id string) (*ProbeInfo, error) {
	c.mu.Lock()
	call := c.probes[id]
	c.mu.Unlock()
	if call != nil {
		select {
		case <-call.done:
			return call.info, call.err
		case <-ctx.Done():
			return nil, ctx.Err()
		}
	}
	info, err := c.Cached(ctx, id)
	if err != nil || info != nil {
		return info, err
	}
	return c.Probe(ctx, id)
}

// ProbeAllInBackground 在后台探测全部执行器（服务启动后调用一次）。
func (c *Catalog) ProbeAllInBackground() {
	for _, id := range c.reg.IDs() {
		c.wg.Add(1)
		go func() {
			defer c.wg.Done()
			if _, err := c.Probe(c.ctx, id); err != nil && c.ctx.Err() == nil {
				c.log.Warn("探测执行器失败", "agent", id, "err", err)
			}
		}()
	}
}

// Close 停止进行中的探测（结束探测进程）并等它们退出。
func (c *Catalog) Close(ctx context.Context) {
	c.cancel()
	done := make(chan struct{})
	go func() {
		c.wg.Wait()
		close(done)
	}()
	select {
	case <-done:
	case <-ctx.Done():
	}
}

// runProbe 做一次探测并写入 agent_probes 表。命令或 requires 缺失时不启动进程。
func (c *Catalog) runProbe(spec Spec, automatic bool) (*ProbeInfo, error) {
	info := &ProbeInfo{ProbedAt: store.Now()}
	av := c.Check(spec)
	info.Available, info.UnavailableReason = av.Available, av.Reason
	if av.Available {
		c.probeProcess(spec, info)
	}
	if !automatic || info.OK() {
		if err := c.saveProbe(spec.ID, info); err != nil {
			return info, err
		}
	}
	if info.Error != "" {
		c.log.Info("执行器探测失败", "agent", spec.ID, "err", info.Error)
	} else if info.Available {
		c.log.Info("执行器探测完成", "agent", spec.ID)
	}
	return info, nil
}

func (c *Catalog) probeProcess(spec Spec, info *ProbeInfo) {
	dir := c.paths.ProbeWorkspace
	if err := os.MkdirAll(dir, config.DirPerm); err != nil {
		info.Error = "创建 probe-workspace 失败：" + err.Error()
		return
	}
	if real, err := filepath.EvalSymlinks(dir); err == nil {
		dir = real
	}
	proc, err := c.Launch(spec, LaunchSpec{Dir: dir})
	if err != nil {
		info.Error = err.Error()
		return
	}
	rec := proc.Record()
	row := c.recordProbeProcess(spec.ID, rec)
	conn := acpclient.New(proc.Stdin, proc.Stdout, acpclient.Options{
		Handler:       acpclient.RejectingHandler{},
		ClientVersion: c.version,
		Logger:        c.log.With("agent", spec.ID, "probe", true),
	})
	ctx, cancel := context.WithTimeout(c.ctx, ProbeTimeout)
	res, err := conn.Probe(ctx, dir, spec.SessionMeta)
	cancel()
	proc.StopContext(c.ctx, CloseStdinGrace, TermGrace)
	c.forgetProbeProcess(spec.ID, row, rec.PID)
	if err != nil {
		msg := err.Error()
		if acpclient.IsAuthRequired(err) {
			msg = "执行器要求先登录：请先在终端里登录该工具。" + msg
		}
		if tail := proc.StderrTail(5); len(tail) > 0 {
			msg += "\nstderr：\n" + strings.Join(tail, "\n")
		}
		info.Error = msg
		return
	}
	caps := res.Initialize.Capabilities
	info.Capabilities = &caps
	info.ConfigOptions = res.ConfigOptions
	if res.Modes != nil {
		info.Modes = res.Modes.Available
	}
}

// recordProbeProcess 把探测进程记进 processes 表，返回行号（失败时为 0）：服务在探测中途被强行杀掉时，
// 下次启动按这条记录清理它（执行器不一定在 stdin 关闭后自己退出）。
func (c *Catalog) recordProbeProcess(agentID string, rec supervisor.Record) int64 {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	var row int64
	err := c.db.Write(ctx, func(tx *store.Tx) error {
		var err error
		row, err = tx.InsertProbeProcess(ctx, store.Process{ProbeAgent: agentID, PID: rec.PID, PGID: rec.PGID, StartedAt: rec.StartedAt, Command: rec.Command})
		return err
	})
	if err != nil {
		c.log.Error("记录探测进程失败", "agent", agentID, "pid", rec.PID, "err", err)
		return 0
	}
	return row
}

// forgetProbeProcess 在探测进程退出（进程组已结束）后删除它的记录。服务退出时也会走到这里。
func (c *Catalog) forgetProbeProcess(agentID string, row int64, pid int) {
	if row == 0 {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := c.db.Write(ctx, func(tx *store.Tx) error { return tx.DeleteProcessRow(ctx, row, pid) }); err != nil {
		c.log.Error("删除探测进程的记录失败", "agent", agentID, "pid", pid, "err", err)
	}
}

func (c *Catalog) saveProbe(id string, info *ProbeInfo) error {
	row := store.AgentProbe{
		AgentID:           id,
		ProbedAt:          info.ProbedAt,
		Available:         info.Available,
		UnavailableReason: info.UnavailableReason,
		Error:             info.Error,
	}
	if info.Capabilities != nil {
		row.CapabilitiesJSON, _ = json.Marshal(info.Capabilities)
		row.ConfigOptionsJSON, _ = json.Marshal(nonNil(info.ConfigOptions))
		row.ModesJSON, _ = json.Marshal(nonNil(info.Modes))
	}
	// 服务退出时探测被打断，结果仍然写入：下次启动会重新探测。
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return c.db.Write(ctx, func(tx *store.Tx) error { return tx.UpsertAgentProbe(ctx, row) })
}

func probeFromRow(row store.AgentProbe) *ProbeInfo {
	info := &ProbeInfo{
		ProbedAt:          row.ProbedAt,
		Available:         row.Available,
		UnavailableReason: row.UnavailableReason,
		Error:             row.Error,
	}
	if len(row.CapabilitiesJSON) > 0 {
		var caps acpclient.Capabilities
		if json.Unmarshal(row.CapabilitiesJSON, &caps) == nil {
			info.Capabilities = &caps
		}
		json.Unmarshal(row.ConfigOptionsJSON, &info.ConfigOptions)
		json.Unmarshal(row.ModesJSON, &info.Modes)
	}
	return info
}

func nonNil[T any](s []T) []T {
	if s == nil {
		return []T{}
	}
	return s
}

// View 返回执行器的 API 表示：可用性实时检查，能力、配置项和原生模式来自探测缓存。
func (c *Catalog) View(ctx context.Context, spec Spec) (apitypes.Agent, error) {
	info, err := c.Cached(ctx, spec.ID)
	if err != nil {
		return apitypes.Agent{}, err
	}
	return c.view(spec, info), nil
}

// List 按注册表顺序返回全部执行器。
func (c *Catalog) List(ctx context.Context) ([]apitypes.Agent, error) {
	rows, err := c.db.ListAgentProbes(ctx)
	if err != nil {
		return nil, err
	}
	cached := map[string]*ProbeInfo{}
	for _, r := range rows {
		cached[r.AgentID] = probeFromRow(r)
	}
	out := make([]apitypes.Agent, 0, len(c.reg.Agents))
	for _, spec := range c.reg.Agents {
		out = append(out, c.view(spec, cached[spec.ID]))
	}
	return out, nil
}

// ViewProbe 把一次探测结果转换为 API 表示。
func (c *Catalog) ViewProbe(spec Spec, info *ProbeInfo) apitypes.Agent { return c.view(spec, info) }

func (c *Catalog) view(spec Spec, info *ProbeInfo) apitypes.Agent {
	av := c.Check(spec)
	a := apitypes.Agent{
		ID:            spec.ID,
		Name:          spec.Name,
		Available:     av.Available,
		Modes:         c.Tiers(spec),
		Isolation:     spec.Isolation,
		SandboxedExec: spec.SandboxedExec,
		ConfigOptions: []apitypes.ConfigOption{},
		NativeModes:   []apitypes.NativeMode{},
	}
	if !av.Available {
		a.UnavailableReason = apitypes.OptString(av.Reason)
		a.InstallHint = apitypes.OptString(spec.InstallHint)
	}
	if info == nil {
		return a
	}
	a.ProbedAt = apitypes.OptTime(info.ProbedAt)
	a.ProbeError = apitypes.OptString(info.Error)
	if info.Capabilities != nil {
		caps := info.Capabilities
		a.Capabilities = &apitypes.AgentCapabilities{
			LoadSession:   caps.LoadSession,
			ResumeSession: caps.ResumeSession,
			ListSessions:  caps.ListSessions,
			CloseSession:  caps.CloseSession,
			Prompt: apitypes.PromptCapabilities{
				Image:           caps.Prompt.Image,
				Audio:           caps.Prompt.Audio,
				EmbeddedContext: caps.Prompt.EmbeddedContext,
			},
		}
	}
	for _, o := range info.ConfigOptions {
		v := apitypes.ConfigOption{
			ID:           o.ID,
			Name:         o.Name,
			Category:     apitypes.OptString(o.Category),
			Type:         o.Type,
			CurrentValue: apitypes.OptString(o.CurrentValue),
			Options:      make([]apitypes.ConfigOptionValue, 0, len(o.Options)),
		}
		for _, ov := range o.Options {
			v.Options = append(v.Options, apitypes.ConfigOptionValue{Value: ov.Value, Name: ov.Name, Description: apitypes.OptString(ov.Description)})
		}
		a.ConfigOptions = append(a.ConfigOptions, v)
	}
	for _, m := range info.Modes {
		a.NativeModes = append(a.NativeModes, apitypes.NativeMode{ID: m.ID, Name: m.Name})
	}
	return a
}

// SupportsTier 报告权限档是否对执行器开放。
func (c *Catalog) SupportsTier(spec Spec, tier string) bool {
	return slices.Contains(c.Tiers(spec), tier)
}
