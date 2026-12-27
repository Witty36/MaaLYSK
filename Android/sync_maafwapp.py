"""按 Android/MaaFwApp 子模块当前检出的提交刷新适配补丁。"""

import ast
import os
import re
import subprocess
import tempfile
from pathlib import Path

from resolve_versions import MIN_MAAFW, Version


def minimum_version(source: str) -> Version:
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "MIN_VERSION" for t in node.targets
        ):
            parts = ast.literal_eval(node.value)
            if isinstance(parts, tuple) and len(parts) == 3 and all(
                type(n) is int and n >= 0 for n in parts
            ):
                return Version(".".join(map(str, parts)))
    raise ValueError("无法解析上游 setup_maa_framework.py 的 MIN_VERSION，请检查版本规则")


def rebase_patch(upstream: Path, patch: Path, header: bytes) -> bytes:
    # 用独立索引读取 HEAD，不改动上游工作区或暂存区。
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))

        def git(*args: str, data: bytes | None = None) -> bytes:
            return subprocess.check_output(
                ["git", "-C", str(upstream), *args], env=env, input=data
            )

        git("read-tree", "HEAD")
        git("apply", "--cached", str(patch.resolve()))
        git("diff", "--cached", "--check")
        candidate = header + git("diff", "--cached", "--no-color", "--binary")
        git("read-tree", "HEAD")
        git("apply", "--cached", "--check", "-", data=candidate)
        return candidate


def sync(android: Path) -> bool:
    upstream = android / "MaaFwApp"
    if not (upstream / ".git").exists():
        raise ValueError("请先执行 git submodule update --init Android/MaaFwApp")
    patch = android / "patches" / "maafwapp-maalysk.patch"
    header, marker, _ = patch.read_bytes().partition(b"diff --git ")
    matches = re.findall(rb"Aliothmoon/MaaFwApp ([0-9a-f]{40})\b", header)
    if not marker or len(matches) != 1:
        raise ValueError("无法识别补丁中的 MaaFwApp 基线")
    old = matches[0].decode()
    new = subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"]).decode().strip()
    if not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (old, new)):
        raise ValueError("MaaFwApp 必须锁定到完整提交 SHA")
    setup = subprocess.check_output(
        ["git", "-C", str(upstream), "show", "HEAD:scripts/setup_maa_framework.py"]
    )
    minimum = minimum_version(setup.decode("utf-8"))
    if minimum > MIN_MAAFW:
        raise ValueError(
            f"上游要求 MaaFramework >= {minimum}，当前下限为 {MIN_MAAFW}。"
            "请核对 Agent 内核和 API 兼容性并更新 Android/resolve_versions.py"
        )

    if old == new:
        print(f"MaaFwApp 补丁基线与子模块一致 {new}")
        return False
    candidate = rebase_patch(upstream, patch, header.replace(old.encode(), new.encode()))
    patch.write_bytes(candidate)
    print(f"MaaFwApp {old} -> {new}, MaaFramework >= {minimum}")
    return True


if __name__ == "__main__":
    sync(Path(__file__).resolve().parent)
