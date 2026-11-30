# FinDashboard Windows 研究沙箱启动器

`finboard-research-sandbox.exe` 供受信任的研究 worker 启动。进程从 stdin 读一份 UTF‑8 JSON，请求完成后向 stdout 写结果。独立启动器只直接启动指定公共目录里的 Windows Python。

## 请求与结果

请求必须带 `python`、`runtime_root`、`code_dir`、`data_dir`、`out_dir`、`profile_ledger`、`mode`、`timeout_seconds`、`memory_mb`、`cpus` 和 `pids_limit`。路径为本机固定 NTFS 驱动器上的绝对路径，`mode` 使用 `factor`、`strategy` 或 `factor_series`。worker 为每次运行准备专用代码副本、时间窗口数据副本和空输出目录，并负责回收这些路径。启动器拒绝重解析点和挂载输入硬链接。

Windows 安装器须只给公共 Python 树授予 `ALL RESTRICTED APPLICATION PACKAGES` 读取与执行权限。业务源码、数据库和凭据保存在私有目录中。启动器会验证公共树根和解释器对运行令牌只读。运行专用 ACL 只修改 worker 提供的代码、数据和输出。临时文件使用输出目录中的隔离子目录或 Windows AppContainer 自身的隔离存储。

返回 `exit_code`、`stdout`、`stderr`、`timed_out`、`oom_killed`、`duration_seconds` 和 `usage`。日志每路保留前 64 KiB，达到上限后继续排空管道。`max_mem_mb` 是 Job 内存提交峰值，`max_cpu_percent` 是采样区间峰值，`stats_samples` 是区间数。初始化和隔离验证失败时，启动器以非零进程码退出并写入不含请求内容的 stderr。

## 隔离与验证

Windows 为每次运行生成 LPAC 身份。Python 的 Windows Side-by-Side 加载需要 `registryRead`，该 capability 对 Windows 允许的 HKLM 注册表项提供只读权限。启动器检查回环豁免，并在恢复线程前校验暂停进程的 LPAC 权限和唯一的 `registryRead` SID。Job Object 在进程创建时纳入整个进程树，约束 CPU、提交内存与活动进程数。超时、调用者退出或启动器终止均会结束 Job 的进程。 [Microsoft AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer) · [Windows 沙箱 capability](https://learn.microsoft.com/en-us/windows/win32/secauthz/createprocessinsandbox) · [Windows Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)

`profile_ledger` 指向实例私有数据目录下的持久子目录。父目录由主机创建，启动器负责初始化账本的私有 ACL。启动器在注册 AppContainer 前持久化记录，并用账本目录身份、运行随机标识、PID 和进程创建时间核对归属。需要回收时以 `--reclaim-profiles` 运行启动器，stdin 传 `{"profile_ledger":"<绝对路径>"}`。成功返回 `removed` 和 `active` 两项计数。彻底卸载应先停服务，再回收 profile。回收失败或仍有活动记录时，保留账本以供重试。

在允许使用 AppContainer 的普通 Windows x64 用户进程中运行以下命令。冒烟测试只复制测试用 Python 标准库，在指定 NTFS 临时目录构造合成文件和回环服务，通过后回收测试目录。

```powershell
cargo test --locked --manifest-path desktop/native-sandbox/Cargo.toml
cargo build --release --locked --manifest-path desktop/native-sandbox/Cargo.toml
python desktop/native-sandbox/tests/smoke_windows.py --launcher desktop/native-sandbox/target/release/finboard-research-sandbox.exe --scratch $env:TEMP
```

安装版启用前需保留成功的 Windows 原生冒烟结果。操作系统拒绝创建 AppContainer 时，执行器直接报错，管理台可通过运行诊断查看具名失败。
