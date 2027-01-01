"""在独立 Windows 数据目录复测原生研究版运行时。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import secrets
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import cast
from unittest.mock import patch
from urllib.error import URLError

from scripts import smoke_research_distribution as research
from scripts.verify_research_upgrade import verify


def _port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return cast(int, listener.getsockname()[1])


def _verify_resources(edition: Path) -> dict[str, object]:
    manifest = json.loads((edition / "native-runtime.json").read_text(encoding="utf-8"))
    assert manifest["backend"] == "windows-native"
    assert manifest["schema_version"] == 1
    def verify(item: tuple[str, str]) -> None:
        relative, checksum = item
        file = (edition / relative).resolve(strict=True)
        assert file.is_relative_to(edition), relative
        with file.open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == checksum, relative
    with ThreadPoolExecutor(max_workers=8) as workers:
        for _ in workers.map(verify, manifest["files"].items()):
            pass
    return cast(dict[str, object], manifest)


class NativeProbe:
    def __init__(self, edition: Path, evidence: Path) -> None:
        self.runtime = edition / "runtime"
        self.logs = evidence
        self.state = evidence / "state"
        self.state.mkdir()
        self.database = self.state / "postgres"
        self.password = secrets.token_hex(32)
        self.db_port, self.port = _port(), _port()
        while self.db_port == self.port:
            self.db_port = _port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.env = {
            **{key: value for key, value in os.environ.items() if not key.upper().startswith("FINBOARD_")},
            "FINBOARD_DB_URL": f"postgresql+psycopg://findashboard:{self.password}@127.0.0.1:{self.db_port}/findashboard",
            "FINBOARD_RESEARCH_STATE_DIR": str(self.state),
            "FINBOARD_PORT": str(self.port),
        }
        if (self.runtime / "finboard-research-sandbox.exe").is_file():
            self.env.update(
                FINBOARD_RESEARCH_SANDBOX_ENABLED="true",
                FINBOARD_RESEARCH_SANDBOX_DRIVER="win_native",
                FINBOARD_RESEARCH_SANDBOX_NATIVE_ROOT=str(edition),
            )
        self.processes: list[subprocess.Popen[bytes]] = []

    def pg(self, program: str, *args: str, auth: bool = False) -> subprocess.CompletedProcess[bytes]:
        env = {**self.env, "PGPASSWORD": self.password} if auth else self.env
        command = [str(self.runtime / "postgres" / "bin" / f"{program}.exe"), *args]
        if program == "pg_ctl":
            # Windows 启动的 postmaster 可能保留 pg_ctl 的管道句柄。
            with (self.logs / "pg-control.log").open("ab") as log:
                return subprocess.run(
                    command, env=env, cwd=self.state, stdout=log, stderr=subprocess.STDOUT,
                    check=True, timeout=80,
                )
        return subprocess.run(
            command, env=env, cwd=self.state, capture_output=True, check=True, timeout=80,
        )

    def python(self, *arguments: str) -> list[str]:
        return [
            str(self.runtime / "python" / "python.exe"), "-I", "-B", "-u",
            str(self.runtime / "app" / "native_entrypoint.py"), *arguments,
        ]

    def init(self) -> None:
        secret = self.state / "test-password"
        secret.write_text(self.password + "\n", encoding="ascii")
        try:
            self.pg("initdb", "-D", str(self.database), "-U", "findashboard", "-E", "UTF8",
                    "--locale=C", "--auth=scram-sha-256", "--pwfile", str(secret))
        finally:
            secret.unlink()
        self._start_database()
        self.pg("createdb", "-h", "127.0.0.1", "-p", str(self.db_port), "-U", "findashboard",
                "findashboard", auth=True)
        self._start_app()

    def _start_database(self) -> None:
        status = subprocess.run([
            str(self.runtime / "postgres" / "bin" / "pg_ctl.exe"), "status", "-D", str(self.database),
        ], cwd=self.state, env=self.env, capture_output=True, check=False, timeout=10)
        if status.returncode == 0:
            self.pg("pg_isready", "-h", "127.0.0.1", "-p", str(self.db_port))
            return
        if status.returncode != 3:
            status.check_returncode()
        self.pg("pg_ctl", "start", "-D", str(self.database), "-w", "-t", "30",
                "-o", f"-h 127.0.0.1 -p {self.db_port}", "-l", str(self.logs / "postgres.log"))

    def _launch(self, command: str, log_name: str) -> None:
        flags: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with (self.logs / log_name).open("ab") as log:
            self.processes.append(subprocess.Popen(
                self.python(command), env=self.env, cwd=self.state, stdout=log, stderr=subprocess.STDOUT,
                creationflags=flags,
            ))

    def _start_app(self) -> None:
        self._launch("migrate-gateway", "gateway.log")
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if self.processes[0].poll() is not None:
                raise RuntimeError("Native migration/gateway exited. See the gateway evidence log.")
            try:
                if research.request(self.base, "/api/research-edition/health")["status"] == "ready":
                    self._launch("worker", "worker.log")
                    return
            except (URLError, RuntimeError):
                pass
            time.sleep(0.2)
        raise TimeoutError("Native gateway did not become healthy")

    def verify_migration_failure(self) -> None:
        port = _port()
        env = {
            **self.env, "FINBOARD_PORT": str(port),
            "FINBOARD_RESEARCH_ALEMBIC_ROOT": str(self.state / "missing-migration-root"),
        }
        result = subprocess.run(
            self.python("migrate-gateway"), env=env, cwd=self.state, capture_output=True, timeout=15,
        )
        assert result.returncode == 1
        assert b"native_migrations_ready" not in result.stdout
        assert json.loads(result.stderr.splitlines()[-1]) == {
            "error": "FileNotFoundError", "role": "migrate-gateway", "stage": "migrate",
        }
        with socket.socket() as client:
            client.settimeout(0.2)
            assert client.connect_ex(("127.0.0.1", port)) != 0

    def verify_restart_recovery(self, *, preview: bool) -> None:
        revoked, preserved = (research.credential("readonly") for _ in range(2))
        cancel_job = f"BJ-{secrets.token_hex(10)}"
        self.pg(
            "psql", "-h", "127.0.0.1", "-p", str(self.db_port), "-U", "findashboard", "-d", "findashboard",
            "-v", "ON_ERROR_STOP=1", "-c",
            "INSERT INTO background_jobs (job_id, kind, queue, status, priority, payload, "
            "payload_checksum, idempotency_key, progress_total, progress_done, attempt, max_attempts, "
            "requested_by, worker_id, started_at, lease_until) VALUES "
            f"('{cancel_job}', 'release_bundle', 'data', 'cancel_requested', 0, '{{}}', "
            f"'{hashlib.sha256(b'{}').hexdigest()}', '{cancel_job}', 2, 1, 1, 3, "
            "'native-smoke', 'exited-native-worker', now(), now() + interval '1 day')",
            auth=True,
        )
        self.stop()
        pending = self.state / "pending-client-revokes"
        pending.mkdir(exist_ok=True)
        marker = pending / revoked.split("_", 2)[1]
        marker.touch()
        self._start_database()
        if preview:
            # Recreate the last MSI schema in this disposable database before restarting.
            self.pg(
                "psql", "-h", "127.0.0.1", "-p", str(self.db_port), "-U", "findashboard",
                "-d", "findashboard", "-v", "ON_ERROR_STOP=1", "-c",
                'ALTER TABLE research_factor_series ADD COLUMN "values" jsonb, '
                'ALTER COLUMN artifact_relpath DROP NOT NULL; '
                "UPDATE alembic_version SET version_num = 'b7d1e94c3a26'",
                auth=True,
            )
        self._start_app()
        if preview:
            revision = self.pg(
                "psql", "-h", "127.0.0.1", "-p", str(self.db_port), "-U", "findashboard",
                "-d", "findashboard", "-Atc", "SELECT version_num FROM alembic_version", auth=True,
            ).stdout.strip()
            assert revision == b"d32a17e8b649", revision
        assert not marker.exists()
        payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        research.request(self.base, "/mcp", payload, token=revoked, expected=401)
        assert research.rpc(self.base, preserved, "tools/list", {})["tools"]
        job = research.request(self.base, f"/api/jobs/{cancel_job}")
        assert (job["status"], job["attempt"]) == ("cancelled", 1), job
        observed = research.call(self.base, preserved, "finboard_job_get", {"job_id": cancel_job})
        assert observed["status"] == job["status"], observed

    def stop(self) -> None:
        for process in self.processes:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)
        self.processes.clear()
        if (self.database / "postmaster.pid").exists():
            self.pg("pg_ctl", "stop", "-D", str(self.database), "-w", "-t", "30", "-m", "fast")

    def commands(self, *args: str, data: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
        # 复用既有分发验收的 HTTP、权限和 ResearchRun 断言, 替换宿主操作。
        if args == ("stop",):
            self.stop()
        elif args[:2] == ("up", "-d"):
            self._start_database()
            if not self.processes:
                self._start_app()
        elif args[:3] == ("exec", "-T", "gateway") and args[5:6] == ("operator",):
            return subprocess.run(
                self.python("operator", *args[6:]), cwd=self.state, env=self.env,
                input=data, capture_output=True, check=True, timeout=40,
            )
        elif args[:4] == ("exec", "-T", "postgres", "psql"):
            return self.pg("psql", "-h", "127.0.0.1", "-p", str(self.db_port), *args[4:], auth=True)
        else:
            raise ValueError("Unexpected distribution smoke operation")
        return subprocess.CompletedProcess(args, 0, b"", b"")


    def sandbox_acceptance(self, edition: Path) -> None:
        repo = Path(__file__).resolve().parents[1]
        scratch = self.logs / "sandbox"
        scratch.mkdir()
        subprocess.run([
            sys.executable, str(repo / "desktop" / "native-sandbox" / "tests" / "smoke_windows.py"),
            "--launcher", str(self.runtime / "finboard-research-sandbox.exe"),
            "--scratch", str(scratch),
            "--python", str(self.runtime / "python" / "python.exe"),
        ], cwd=repo, check=True, timeout=240)
        # 使用本次私有 PostgreSQL 上的另一份库, 保留刚完成的样例运行证据。
        test_db = self.env["FINBOARD_DB_URL"].removesuffix("/findashboard") + "/findashboard_sandbox_test"
        test_env = {
            **self.env,
            "FINBOARD_DB_URL": test_db,
            "FINBOARD_TEST_DB_URL": test_db,
            "FINBOARD_SANDBOX_NATIVE_E2E_ROOT": str(edition),
            "PYTHONPATH": os.pathsep.join(str(path) for path in sorted((repo / "packages").glob("*/src"))),
        }
        subprocess.run([
            "uv", "run", "--no-sync", "pytest", "--no-cov",
            "tests/integration/test_research_sandbox_docker_e2e.py",
            "tests/integration/test_promotion_chain_closure.py::"
            "TestFactorScreenPromotionChain::test_full_chain_submit_to_promotion[win_native]",
            "-q",
        ], cwd=repo, env=test_env, check=True, timeout=600)

    def reclaim_profiles(self) -> None:
        ledger = self.state.parent / "sandbox-profiles"
        if ledger.exists():
            subprocess.run(
                [str(self.runtime / "finboard-research-sandbox.exe"), "--reclaim-profiles"],
                input=json.dumps({"profile_ledger": str(ledger)}).encode(),
                cwd=self.state, env=self.env, check=True, timeout=30,
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resources", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--sandbox-tests", action="store_true")
    args = parser.parse_args()
    if sys.platform != "win32" or not __debug__:
        parser.error("Native research smoke requires Windows and enabled assertions")
    edition = args.resources.resolve(strict=True)
    verify_start = time.monotonic()
    manifest = _verify_resources(edition)
    verify_s = time.monotonic() - verify_start
    evidence = (args.evidence_dir / f"native-{secrets.token_hex(6)}").resolve()
    evidence.mkdir(parents=True)
    print(f"Native evidence: {evidence}", flush=True)
    probe = NativeProbe(edition, evidence)
    start = time.monotonic()
    try:
        probe.init()
        ready = time.monotonic() - start
        health = research.request(probe.base, "/api/research-edition/health")
        runtime = {key: manifest[key] for key in ("backend", "channel", "version", "source_revision")}
        assert health["runtime"] == runtime
        start = time.monotonic()
        release = research.import_included_sample(probe.base)
        import_s = time.monotonic() - start
        assert research.import_included_sample(probe.base) == release
        os.environ["FINBOARD_EXPECT_DOC_REVISION"] = str(manifest["source_revision"])
        with patch.object(research, "compose", probe.commands):
            report = research.smoke(
                probe.base, edition / "starter.zip", restart=True, preinstalled_release=release,
                enforce_reference_worker_budget=False,
            )
            probe.verify_restart_recovery(preview=manifest["channel"] == "preview")
        assert research.import_included_sample(probe.base) == release
        report["desktop_reference_sha256"] = verify(probe.port, report["topic_id"], report["run_id"])
        for document in ("starter-exercise.md", "study-questions.md"):
            source = research.request(probe.base, f"/api/research/docs/{document}")
            assert source["path"] == document
            assert source["content"].strip()
        report["study_sources_verified"] = True
        worker_build = json.dumps({"event": "native_worker_build", **runtime})
        assert worker_build in (evidence / "worker.log").read_text(encoding="utf-8").splitlines()
        report.update(
            backend=manifest["backend"], revision=manifest["source_revision"], version=manifest["version"],
            environment=platform.platform(), first_ready_s=round(ready, 3),
            resource_verify_s=round(verify_s, 3), cold_with_verify_s=round(verify_s + ready, 3),
            import_s=round(import_s, 3), repeat_import_verified=True,
            postgres=probe.pg("postgres", "--version").stdout.decode().strip(),
        )
        probe.verify_migration_failure()
        report["migration_failure_stays_offline"] = True
        report["offline_client_revocation_verified"] = True
        report["cancelled_job_stays_cancelled_on_restart"] = True
        (evidence / "evidence.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        if args.sandbox_tests:
            probe.sandbox_acceptance(edition)
            report["sandbox_acceptance"] = True
            (evidence / "evidence.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False))
    finally:
        try:
            probe.stop()
        finally:
            probe.reclaim_profiles()


if __name__ == "__main__":
    main()
