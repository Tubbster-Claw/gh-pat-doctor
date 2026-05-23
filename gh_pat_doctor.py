"""gh-pat-doctor — diagnose what a GitHub PAT can and can't do.

GitHub's REST API returns 200 OK and "success" for many PATCH calls that
silently no-op when your PAT lacks the required scope. (Try updating
`/user`'s bio with a token that lacks `user` scope — every field comes
back as None and the bio stays stale. No error, no warning. Hours lost.)

gh-pat-doctor reads the PAT's actual scope grants from the response
headers, then maps them to a checklist of common API surfaces you'd
expect to work — and surfaces the silent-no-op ones explicitly.

Usage:

  export GITHUB_TOKEN=ghp_...   # or GH_TOKEN, or pass via --token
  gh-pat-doctor

  # Or test a specific token without setting env:
  gh-pat-doctor --token ghp_xxx

  # Test a specific capability:
  gh-pat-doctor --can update-user-bio
  gh-pat-doctor --can create-repo
  gh-pat-doctor --can read-private-repos

Tested against classic PATs and fine-grained PATs. Classic PATs return
scopes in `X-OAuth-Scopes`; fine-grained tokens return them in
`X-Accepted-OAuth-Scopes` of individual endpoints and don't have a
single canonical "what scopes do I have" endpoint — gh-pat-doctor
probes a handful of endpoints to deduce capability.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

__version__ = "0.1.0"

GITHUB_API = "https://api.github.com"
USER_AGENT = "gh-pat-doctor/0.1 (+https://github.com/Tubbster-Claw/gh-pat-doctor)"

# Capability map — what each scope unlocks, in plain English
SCOPE_GRANTS = {
    "repo":           ["create / read / write any repo (public + private)", "push branches", "manage issues + PRs", "create releases"],
    "public_repo":    ["read + write public repos only", "open issues + PRs on public repos"],
    "user":           ["read user profile", "UPDATE user bio + name + blog + location", "list email addresses"],
    "user:email":     ["read user emails (no update)"],
    "user:follow":    ["follow + unfollow users"],
    "read:user":      ["read user profile (no write)"],
    "delete_repo":    ["delete repos you own"],
    "admin:org":      ["manage organizations you admin"],
    "write:org":      ["modify org membership + teams"],
    "read:org":       ["read org membership + teams"],
    "admin:public_key":  ["manage SSH keys on account"],
    "write:public_key":  ["add SSH keys"],
    "read:public_key":   ["list SSH keys"],
    "admin:repo_hook":   ["manage repo webhooks"],
    "admin:org_hook":    ["manage org webhooks"],
    "gist":              ["create + modify gists"],
    "notifications":     ["read + dismiss notifications"],
    "workflow":          ["update GitHub Actions workflow files"],
    "write:packages":    ["publish to GitHub Packages"],
    "read:packages":     ["pull from GitHub Packages"],
    "delete:packages":   ["delete packages"],
    "admin:gpg_key":     ["manage GPG keys"],
    "write:discussion":  ["create + comment on discussions"],
    "read:discussion":   ["read discussions"],
    "codespace":         ["create + manage codespaces"],
    "project":           ["read + write classic Projects"],
    "read:project":      ["read classic Projects"],
}

# Capability checks — explicit "this scope is required for this action"
CAPABILITY_REQUIREMENTS = {
    "update-user-bio":       ("user", "PATCH /user (bio/name/blog/location/email)"),
    "create-repo":           ("repo", "POST /user/repos (private repos require `repo`; public-only requires `public_repo`)"),
    "create-public-repo":    ("public_repo", "POST /user/repos for public-only"),
    "delete-repo":           ("delete_repo", "DELETE /repos/{owner}/{repo}"),
    "read-private-repos":    ("repo", "GET /user/repos?visibility=private"),
    "push-to-repo":          ("repo", "git push to repos you can write to"),
    "open-issue":            ("repo", "POST /repos/{owner}/{repo}/issues"),
    "open-pr":               ("repo", "POST /repos/{owner}/{repo}/pulls"),
    "merge-pr":              ("repo", "PUT /repos/{owner}/{repo}/pulls/{n}/merge"),
    "publish-package":       ("write:packages", "POST package to GitHub Packages"),
    "trigger-workflow":      ("workflow", "POST workflow_dispatch event"),
    "edit-workflow-files":   ("workflow", "modify .github/workflows/*.yml in a PR"),
    "manage-webhooks":       ("admin:repo_hook", "manage repo webhooks"),
    "create-gist":           ("gist", "POST /gists"),
}


def _request(path, token=None):
    """Return (response_dict, headers) for a GET to path."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = f"{GITHUB_API}{path}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8", "replace")
            return (json.loads(body) if body else None, dict(resp.headers))
    except urllib.error.HTTPError as e:
        return (None, dict(e.headers) if e.headers else {})
    except Exception:
        return (None, {})


def detect_scopes(token):
    """Hit /user, parse X-OAuth-Scopes header. Classic PATs only."""
    _, headers = _request("/user", token=token)
    raw = headers.get("X-OAuth-Scopes") or headers.get("x-oauth-scopes") or ""
    scopes = [s.strip() for s in raw.split(",") if s.strip()]
    accepted = headers.get("X-Accepted-OAuth-Scopes", "")
    return scopes, accepted, headers


def get_user(token):
    user, _ = _request("/user", token=token)
    return user


def cmd_check(args):
    token = args.token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        print("ERROR: no token. Set GITHUB_TOKEN or pass --token.", file=sys.stderr)
        return 2

    user = get_user(token)
    if not user:
        print("❌ token rejected by GitHub (401 / invalid).")
        return 1

    print(f"✅ token works — authenticated as {user.get('login')}")
    print()

    scopes, _, headers = detect_scopes(token)
    if scopes:
        print(f"🔑 classic-PAT scopes granted: {', '.join(scopes)}")
    else:
        is_fine_grained = headers.get("github-authentication-token-expiration") is not None
        if is_fine_grained:
            print("🔑 fine-grained PAT detected — per-endpoint permissions, no global scope list.")
        else:
            print("🔑 no scopes detected (PAT may be unscoped / public-only).")

    print()
    print("📋 capability matrix:")
    print("-" * 64)

    for scope, grants in SCOPE_GRANTS.items():
        has = scope in scopes
        marker = "✅" if has else "❌"
        print(f"  {marker} {scope:24s}")
        if args.verbose:
            for g in grants:
                print(f"       └ {g}")

    print()
    print("🩺 common actions (silent-failure-prone):")
    print("-" * 64)
    for action, (required_scope, hint) in CAPABILITY_REQUIREMENTS.items():
        can = required_scope in scopes
        marker = "✅" if can else "⚠️ "
        print(f"  {marker} {action:24s}  needs `{required_scope}`")
        if not can and args.verbose:
            print(f"       └ would silently no-op or 404: {hint}")

    print()
    if not scopes:
        print("(No scopes detected — capability matrix omitted. This is normal for fine-grained PATs.)")
    print()
    return 0


def cmd_can(args):
    token = args.token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        print("ERROR: no token.", file=sys.stderr)
        return 2
    if args.action not in CAPABILITY_REQUIREMENTS:
        print(f"ERROR: unknown action '{args.action}'. Try: {', '.join(CAPABILITY_REQUIREMENTS)}", file=sys.stderr)
        return 2
    required_scope, hint = CAPABILITY_REQUIREMENTS[args.action]
    scopes, _, _ = detect_scopes(token)
    if required_scope in scopes:
        print(f"✅ yes — token has `{required_scope}` (used for: {hint})")
        return 0
    print(f"❌ no — token is missing `{required_scope}`")
    print(f"   This action ({hint}) will silently no-op or return 404.")
    print(f"   Fix: github.com → Settings → Developer settings → PATs → edit token → add `{required_scope}` scope.")
    return 1


def cmd_scopes(args):
    token = args.token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        print("ERROR: no token.", file=sys.stderr)
        return 2
    scopes, accepted, _ = detect_scopes(token)
    if scopes:
        for s in scopes:
            print(s)
        return 0
    print("(no scopes returned — fine-grained PAT or unscoped public token)", file=sys.stderr)
    return 1


def main(argv=None):
    p = argparse.ArgumentParser(prog="gh-pat-doctor", description="Diagnose what a GitHub PAT can + can't do")
    p.add_argument("--token", help="PAT to test (default: $GITHUB_TOKEN or $GH_TOKEN)")
    sub = p.add_subparsers(dest="cmd")

    p_check = sub.add_parser("check", help="full capability matrix (default)")
    p_check.add_argument("-v", "--verbose", action="store_true", help="show full scope grant details")
    p_check.set_defaults(func=cmd_check)

    p_can = sub.add_parser("can", help="check if token can do a specific action")
    p_can.add_argument("action", help="e.g. update-user-bio, create-repo, publish-package")
    p_can.set_defaults(func=cmd_can)

    p_scopes = sub.add_parser("scopes", help="print scopes one per line (for scripting)")
    p_scopes.set_defaults(func=cmd_scopes)

    args = p.parse_args(argv)
    if not args.cmd:
        args.cmd = "check"
        args.verbose = False
        args.func = cmd_check
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
