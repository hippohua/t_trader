# -*- coding: utf-8 -*-
"""走 GitHub API 推送本地变更（本机 github.com 主域名被代理劫持，git push 不可用）。

用法：
    python push.py "提交说明"

原理：读取 git 本地工作区相对远端的变更（新增/修改/删除），
用 GitHub REST API 逐文件 PUT/DELETE 同步到 hippohua/t_trader。
"""
import base64
import os
import subprocess
import sys

import requests

REPO = "hippohua/t_trader"
BRANCH = "main"
ROOT = os.path.dirname(os.path.abspath(__file__))


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def get_token():
    r = subprocess.run(["git", "credential", "fill"],
                       input="protocol=https\nhost=github.com\n",
                       capture_output=True, text=True)
    creds = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
    token = creds.get("password", "")
    if not token:
        raise SystemExit("未找到 GitHub 凭据，请先配置 git credential")
    return token


def main():
    message = sys.argv[1] if len(sys.argv) > 1 else "update from local"
    token = get_token()
    headers = {"Authorization": "Bearer " + token,
               "Accept": "application/vnd.github+json",
               "User-Agent": "t_trader-push"}

    # 用 API 拿到远端当前文件树（含 blob sha）
    r = requests.get("https://api.github.com/repos/%s/git/trees/%s?recursive=1"
                     % (REPO, BRANCH), headers=headers, timeout=30)
    if r.status_code != 200:
        raise SystemExit("读取远端树失败: %s %s" % (r.status_code, r.text[:200]))
    remote = {item["path"]: item["sha"] for item in r.json().get("tree", [])
              if item["type"] == "blob"}

    # 本地文件（排除 .git 和本脚本自己）
    local = {}
    for dp, dns, fns in os.walk(ROOT):
        dns[:] = [d for d in dns if d != ".git"]
        for fn in fns:
            path = os.path.relpath(os.path.join(dp, fn), ROOT).replace(os.sep, "/")
            if path == "push.py":
                continue
            local[path] = os.path.join(dp, fn)

    changed = 0
    # 新增或修改
    for path, full in local.items():
        with open(full, "rb") as fh:
            content = fh.read()
        # 用 blob sha 判断是否变化，避免无谓提交
        import hashlib
        blob_sha = hashlib.sha1(("blob %d\0" % len(content)).encode() + content).hexdigest()
        if remote.get(path) == blob_sha:
            continue
        payload = {"message": message, "content": base64.b64encode(content).decode()}
        if path in remote:
            payload["sha"] = remote[path]
        url = "https://api.github.com/repos/%s/contents/%s" % (REPO, path)
        resp = requests.put(url, json=payload, headers=headers, timeout=30)
        if resp.status_code not in (200, 201):
            print("FAIL %s %s %s" % (path, resp.status_code, resp.text[:150]))
        else:
            print("PUSHED %s" % path)
            changed += 1

    # 删除远端已不存在的文件
    for path, sha in remote.items():
        if path in local:
            continue
        url = "https://api.github.com/repos/%s/contents/%s" % (REPO, path)
        resp = requests.delete(url, json={"message": message, "sha": sha},
                               headers=headers, timeout=30)
        if resp.status_code == 200:
            print("DELETED %s" % path)
            changed += 1
        else:
            print("FAIL delete %s %s" % (path, resp.status_code))

    print("DONE: %d file(s) synced to https://github.com/%s" % (changed, REPO))


if __name__ == "__main__":
    main()
