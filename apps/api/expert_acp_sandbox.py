import json
import shutil
import sys
from pathlib import Path

from apps.api.expert_store import ExpertError
from apps.workspace.paths import WB_ROOT


def protected_paths():
    return {WB_ROOT / ".env", WB_ROOT / "runs", *(Path.home() / n for n in
            (".ssh", ".gnupg", ".claude", ".codex", ".pi", "Library/Keychains"))}


def check_material(material, protected):
    if material == Path("/") or any(material.is_relative_to(p) for p in protected):
        raise ExpertError("不能以系统根或受保护的目录作为任务资料", 403)


def sandbox_programs():
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
        return ["/usr/bin/sandbox-exec"]
    if sys.platform.startswith("linux"):
        pasta, bwrap = shutil.which("pasta"), shutil.which("bwrap")
        if pasta and bwrap:
            # 新网络命名空间可访问模型服务，关闭宿主回环映射和所有自动端口转发。
            return [pasta, "--config-net", "--no-map-gw", "-t", "none", "-u", "none", "-T", "none", "-U", "none",
                    "--", bwrap, "--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc",
                    "--unshare-uts", "--unshare-user", "--cap-drop", "ALL"]
    raise ExpertError("ACP 需要 macOS sandbox-exec 或 Linux bubblewrap 和 pasta 来隔离资料与控制服务", 503)


def runtime_paths(commands):
    paths = set()
    for command in commands:
        if not command:
            continue
        path = Path(command).resolve(strict=True)
        paths.add(path)
        # npm 的全局安装按包开放；仓库为适配器单独安装了扁平的依赖树。
        for parent in path.parents:
            if parent.name == "node_modules":
                if parent == WB_ROOT / ".venv/acp-adapters/node_modules":
                    paths.add(parent)
                else:
                    parts = path.relative_to(parent).parts
                    package = parts[:2] if parts[0].startswith("@") else parts[:1]
                    paths.add(parent.joinpath(*package))
                break
    return paths


def sandbox(directory, writable, readonly, *, material, inputs, upstream, private_root, runtime=(), hidden=(), keychain=False):
    prefix = sandbox_programs()
    # 业务目标来自宿主已核验的路径。若路径在派发前被替换为别名，拒绝重新解析后的扩大授权。
    for path in (material, directory, *writable, *readonly, inputs, upstream):
        if Path(path) != Path(path).resolve():
            raise ExpertError("沙箱路径发生变化，请重新核对资料和步骤范围", 409)
    protected = {Path(private_root).resolve(), *map(Path, hidden)}
    check_material(material, protected)
    if any(p.is_relative_to(Path(w)) for w in (directory, *writable) for p in protected):
        raise ExpertError("步骤写范围包含受保护的目录", 403)
    system = ["/usr/bin", "/bin", "/usr/lib", "/lib", "/lib64", "/usr/share/zoneinfo",
              "/etc/ssl/certs", "/etc/ssl/cert.pem", "/etc/ssl/openssl.cnf", "/etc/resolv.conf", "/etc/hosts", "/etc/passwd",
              "/etc/nsswitch.conf", "/etc/ld.so.cache", "/etc/localtime"]
    if sys.platform == "darwin":
        system += ["/System/Library", "/Library/Apple/System/Library", "/private/var/db/timezone",
                   "/usr/share/icu", "/dev/null", "/dev/random", "/dev/urandom", "/dev/fd"]
        for prefix_dir in (Path("/opt/homebrew"), Path("/usr/local")):
            for name in ("openssl.cnf", "cert.pem"):
                system.extend((prefix_dir / "etc").glob("openssl@*/" + name))
    # 外层资料挂载后遮住私有根，再单独开放本步的快照、交付和业务文件。
    mounts = {Path(p): "read" for p in system if Path(p).exists()}
    mounts.update(dict.fromkeys(runtime, "read"))
    mounts[material] = "read"
    for p in protected:
        if p.is_relative_to(material) and p.exists():
            mounts[p] = "hide"
    for p in (inputs, upstream):
        if p.is_dir():
            mounts[p] = "read"
    mounts.update({Path(p): "write" for p in (directory, *writable)})
    mounts.update({Path(p): "read" for p in readonly})
    ordered = sorted(mounts.items(), key=lambda item: len(item[0].parts))
    if sys.platform == "darwin":
        def quote(path):
            return json.dumps(str(path), ensure_ascii=False)

        rules = ["(version 1)", "(deny default)", '(import "system.sb")',
                 "(allow process-exec* process-fork sysctl-read system-info)",
                 "(allow signal (target same-sandbox))", "(allow file-read-metadata)",
                 '(allow network-outbound (remote tcp "*:*") (remote udp "*:53") (literal "/private/var/run/mDNSResponder"))',
                 '(deny network-outbound (remote ip "localhost:*"))',
                 '(allow mach-lookup (global-name "com.apple.mDNSResponder") (global-name "com.apple.SystemConfiguration.DNSConfiguration"))',
                 # Homebrew Node 随链接器加载 Cellar 内的共享库。
                 '(allow file-read* file-map-executable (regex #"^/(opt/homebrew|usr/local)/Cellar/[^/]+/[^/]+/lib/[^/]+\\.dylib"))']
        if keychain:
            rules.append('(allow mach-lookup (global-name "com.apple.SecurityServer")'
                         ' (global-name "com.apple.securityd.xpc") (global-name "com.apple.securityd"))')
        for path, mode in ordered:
            target = f"(subpath {quote(path.resolve())})"
            if mode == "hide":
                rules.append(f"(deny file-read* file-map-executable file-write* {target})")
                continue
            rules.append(f"(allow file-read* file-map-executable {target})")
            rules.append(f"({'allow' if mode == 'write' else 'deny'} file-write* {target})")
            if mode == "read":
                for ancestor in path.parents:
                    if any(ancestor.is_relative_to(Path(w)) for w in (directory, *writable)):
                        rules.append(f"(deny file-write-unlink (literal {quote(ancestor)}))")
        rules.append('(allow file-write-data (literal "/dev/null") (subpath "/dev/fd"))')
        return [*prefix, "-p", "\n".join(rules)]
    args = [*prefix, "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path, mode in ordered:
        if mode == "hide":
            args.extend(["--tmpfs", str(path)] if path.is_dir() else ["--ro-bind", "/dev/null", str(path)])
        elif path.exists():
            # 网络命名空间不能使用宿主回环上的 systemd-resolved stub。
            resolved_dns = Path("/run/systemd/resolve/resolv.conf")
            source = resolved_dns if path == Path("/etc/resolv.conf") and resolved_dns.exists() else path
            args.extend(["--bind" if mode == "write" else "--ro-bind", str(source), str(path)])
        else:
            raise ExpertError("Linux ACP 沙箱需要已存在的挂载目标：" + str(path), 409)
    return [*args, "--"]
