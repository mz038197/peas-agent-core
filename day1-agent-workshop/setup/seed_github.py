"""在自己的 it-support-demo repo 建立示範用的 PR。

每個 PR 的分支名稱都帶 Jira 工單編號，CI 結果是刻意設計的：
  SUP-3-fix-vpn-timeout   CI 通過
  SUP-5-password-policy   CI 失敗（改了密碼長度，但沒有更新測試）
  SUP-8-disk-alert        CI 通過

前提：
  1. 已經用範本建立自己的 it-support-demo repo。
  2. 已經安裝 GitHub CLI，並執行過 gh auth login。

執行（在 day1-agent-workshop 資料夾中）：
  uv run python setup/seed_github.py
  uv run python setup/seed_github.py --repo 你的帳號/it-support-demo

重複執行是安全的：已經存在的分支和 PR 會跳過。
"""

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

# 每個 PR：分支、標題、說明，以及要修改的檔案（舊字串 → 新字串）。
PULL_REQUESTS = [
    {
        "branch": "SUP-3-fix-vpn-timeout",
        "title": "SUP-3 VPN 連線逾時：預設 timeout 從 5 秒改成 30 秒",
        "body": "Jira：SUP-3\n\n遠端使用者常在網路較慢時連線逾時。把預設 timeout 改成 30 秒，並更新測試。",
        "changes": {
            "it_tools/vpn.py": [("DEFAULT_TIMEOUT_SECONDS = 5", "DEFAULT_TIMEOUT_SECONDS = 30")],
            "tests/test_vpn.py": [("DEFAULT_TIMEOUT_SECONDS == 5", "DEFAULT_TIMEOUT_SECONDS == 30")],
        },
    },
    {
        "branch": "SUP-5-password-policy",
        "title": "SUP-5 密碼規則更新：最短長度從 8 改成 12",
        "body": "Jira：SUP-5\n\n配合資安稽核，密碼最短長度改成 12 個字元。",
        # 故意只改程式、不改測試，讓 CI 失敗。
        "changes": {
            "it_tools/password.py": [("MIN_LENGTH = 8", "MIN_LENGTH = 12")],
        },
    },
    {
        "branch": "SUP-8-disk-alert",
        "title": "SUP-8 磁碟空間警示：新增 needs_alert()",
        "body": "Jira：SUP-8\n\n磁碟用量超過門檻時發出警示，預設門檻是 90%。",
        "changes": {
            "it_tools/disk.py": [
                (
                    'return round(used_gb / total_gb * 100, 1)\n',
                    'return round(used_gb / total_gb * 100, 1)\n\n\n'
                    'def needs_alert(used_gb: float, total_gb: float, threshold: float = 90) -> bool:\n'
                    '    """用量達到門檻百分比時回傳 True。"""\n'
                    '    return usage_percent(used_gb, total_gb) >= threshold\n',
                )
            ],
            "tests/test_disk.py": [
                ("from it_tools.disk import usage_percent", "from it_tools.disk import needs_alert, usage_percent"),
                (
                    "        usage_percent(1, 0)\n",
                    "        usage_percent(1, 0)\n\n\n"
                    "def test_needs_alert():\n"
                    "    assert needs_alert(95, 100)\n"
                    "    assert not needs_alert(50, 100)\n",
                ),
            ],
        },
    },
]


def gh_api(path: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict | list]:
    """呼叫 GitHub API。回傳 (結束代碼, JSON 內容)。"""
    cmd = ["gh", "api", path, "--method", method]
    if body is not None:
        cmd += ["--input", "-"]
    result = subprocess.run(
        cmd,
        input=json.dumps(body) if body is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    try:
        data = json.loads(result.stdout) if result.stdout.strip() else {}
    except json.JSONDecodeError:
        data = {"raw": result.stdout}
    return result.returncode, data


def fail(message: str) -> None:
    print(f"錯誤：{message}")
    sys.exit(1)


def main() -> None:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    parser = argparse.ArgumentParser(description="建立示範用的 PR")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPO"), help="帳號/repo，預設讀 .env 的 GITHUB_REPO")
    repo = parser.parse_args().repo

    if not shutil.which("gh"):
        fail("找不到 gh。請先安裝 GitHub CLI：https://cli.github.com/")
    if subprocess.run(["gh", "auth", "status"], capture_output=True).returncode != 0:
        fail("gh 還沒有登入。請先執行 gh auth login")
    if not repo or "/" not in repo:
        fail("請用 --repo 指定 repo，或在 .env 設定 GITHUB_REPO=你的帳號/it-support-demo")

    code, info = gh_api(f"repos/{repo}")
    if code != 0:
        fail(f"找不到 repo {repo}。請確認已經用範本建立它，名稱也正確。")
    base = info["default_branch"]
    _, ref = gh_api(f"repos/{repo}/git/ref/heads/{base}")
    base_sha = ref["object"]["sha"]
    print(f"repo：{repo}（基準分支 {base}）\n")

    for pr in PULL_REQUESTS:
        branch = pr["branch"]
        print(f"── {branch}")

        # 1. 建立分支
        code, _ = gh_api(f"repos/{repo}/git/ref/heads/{branch}")
        if code == 0:
            print("   分支已經存在，跳過建立和修改")
        else:
            gh_api(f"repos/{repo}/git/refs", "POST", {"ref": f"refs/heads/{branch}", "sha": base_sha})
            print("   建立分支")

            # 2. 修改檔案，每個檔案一個 commit
            for file_path, replacements in pr["changes"].items():
                code, file_info = gh_api(f"repos/{repo}/contents/{file_path}?ref={branch}")
                if code != 0:
                    fail(f"讀不到 {file_path}。這個 repo 是用範本建立的嗎？")
                text = base64.b64decode(file_info["content"]).decode("utf-8").replace("\r\n", "\n")
                for old, new in replacements:
                    if old not in text:
                        fail(f"{file_path} 裡找不到要修改的內容：{old!r}")
                    text = text.replace(old, new, 1)
                code, _ = gh_api(
                    f"repos/{repo}/contents/{file_path}",
                    "PUT",
                    {
                        "message": f"{branch.split('-')[0]}-{branch.split('-')[1]}: update {file_path}",
                        "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
                        "sha": file_info["sha"],
                        "branch": branch,
                    },
                )
                if code != 0:
                    fail(f"無法修改 {file_path}")
                print(f"   修改 {file_path}")

        # 3. 開 PR
        owner = repo.split("/")[0]
        _, existing = gh_api(f"repos/{repo}/pulls?head={owner}:{branch}&state=all")
        if existing:
            print(f"   PR 已經存在：{existing[0]['html_url']}")
            continue
        code, created = gh_api(
            f"repos/{repo}/pulls", "POST", {"title": pr["title"], "head": branch, "base": base, "body": pr["body"]}
        )
        if code != 0:
            fail(f"無法開 PR：{created}")
        print(f"   開 PR：{created['html_url']}")

    print("\n完成。CI 大約 1 分鐘後跑完，可以在 repo 的 Pull requests 頁面查看結果。")
    print("預期結果：SUP-3 通過、SUP-5 失敗、SUP-8 通過。")


if __name__ == "__main__":
    main()
