from __future__ import annotations

from pathlib import Path

from .runtime import AgentRuntime


def ensure_sample_repo(workspace: Path) -> None:
    sample_dir = workspace / "sample_repo"
    sample_dir.mkdir(exist_ok=True)
    (sample_dir / "README.md").write_text(
        "# Sample Repo\n\nThis repo is used to test checkpoint, memory reuse, and trace replay.\n",
        encoding="utf-8",
    )
    (sample_dir / "service.py").write_text(
        "class OrderService:\n"
        "    def create_order(self, user_id: str, sku: str) -> dict:\n"
        "        return {'user_id': user_id, 'sku': sku, 'status': 'created'}\n",
        encoding="utf-8",
    )
    (sample_dir / "agent_config.json").write_text(
        '{"context_budget": 6000, "checkpoint": true, "trace": true}\n',
        encoding="utf-8",
    )


def main() -> None:
    workspace = Path.cwd()
    ensure_sample_repo(workspace)

    runtime = AgentRuntime(workspace)
    interrupted = runtime.start(
        "分析 sample_repo，生成一份 runtime report，并验证 checkpoint/resume。",
        stop_after_step=1,
    )
    print(f"interrupted_run_id={interrupted.run_id}")
    print(f"completed_after_interrupt={interrupted.completed}")

    resumed = runtime.resume(interrupted.run_id)
    print(f"completed_after_resume={resumed.completed}")
    print(f"visited_files={len(resumed.visited_files)}")
    print("artifacts:")
    for artifact in resumed.artifacts:
        print(f"- {artifact.path}")

    follow_up = runtime.start("follow-up：复用已有文件摘要，再生成一次报告。")
    print(f"follow_up_run_id={follow_up.run_id}")
    print(f"follow_up_completed={follow_up.completed}")


if __name__ == "__main__":
    main()
