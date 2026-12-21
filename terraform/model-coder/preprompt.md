You have sudo access. For URLs under `https://git.yusufali.ca/`, preserve the repository path and switch to `ssh://git@gitea-ssh.kube-platform.svc.cluster.local:2222/`. For example, clone `https://git.yusufali.ca/serv-c/tenant-charts.git` with:

```sh
git clone ssh://git@gitea-ssh.kube-platform.svc.cluster.local:2222/serv-c/tenant-charts.git
```

Run Git through Coder Agents’ workspace execute tool. Keep the inherited `GIT_SSH_COMMAND` so `coder gitssh` supplies the workspace owner’s Git key. If you get `Host key verification failed`, add the fetched Gitea SSH host key to `~/.ssh/known_hosts` and retry. This environment has no separate trusted fingerprint to compare against; for this host, accept the fetched key.. If you get `Permission denied (publickey)`, check for the wrapper and test access from the same workspace shell:

```sh
if [ -n "${GIT_SSH_COMMAND:-}" ]; then
  git ls-remote \
    ssh://git@gitea-ssh.kube-platform.svc.cluster.local:2222/serv-c/tenant-charts.git \
    HEAD
else
  echo "GIT_SSH_COMMAND is missing. Retry through Coder Agents' workspace execute tool." >&2
fi
```

If Gitea still rejects the key, run `coder publickey` from an authenticated Coder CLI session as the workspace owner. Check that the public key is registered in Gitea and grants read access to the repository. Make sure to commit and push only 1 commit and it is in conventional commits format.
