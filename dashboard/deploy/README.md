# Hosting PPMA's board on the CI box

`Jianyu010/PPMA` is private, so GitHub Pages cannot serve the board. The hosted copy runs on
`ppma-ci-cn` (113.44.239.137) instead, collects into a directory only the dashboard account can
write, and puts basic auth in front of it. The collector still runs with `GSB_ALLOW_PRIVATE=1` and
never publishes anywhere.

## Layout on the host

| Path | Owner | What |
| --- | --- | --- |
| `/opt/ppma-dashboard/dashboard` | root | code, read-only to the service |
| `/var/lib/ppma-dashboard/dist` | `ppma-dash` | generated site served by `server.py` |
| `/var/lib/ppma-dashboard/history.json` | `ppma-dash` | per-day history the trend cards read |
| `/etc/ppma-dashboard.env` | root:`ppma-dash`, 0640 | `GITHUB_TOKEN` and `GSB_ALLOW_PRIVATE=1` |
| `/etc/nginx/ppma-dashboard.htpasswd` | root:`nginx`, 0640 | basic-auth users |

The three units live in this directory: `ppma-dashboard.service` serves `127.0.0.1:8790`,
`ppma-dashboard-collect.service` runs one collection, and `ppma-dashboard-collect.timer` fires it
every 30 minutes (`OnCalendar=*:0/30`, plus once three minutes after boot). nginx listens on 8088
and proxies to loopback; port 80 on this host belongs to an unrelated container.

`ppma-dashboard.service` also reads `/etc/ppma-dashboard.env` (`EnvironmentFile=-…`, optional): its
`GITHUB_TOKEN` is what the overview page's two buttons dispatch a Nightly or a Weekly run with
(#2112). Remove the file or blank the token and the board still serves, with the buttons disabled.

## First install

```bash
dnf -y install nginx httpd-tools
useradd --system --home-dir /var/lib/ppma-dashboard --create-home --shell /sbin/nologin ppma-dash
install -d -o ppma-dash -g ppma-dash -m 0750 /var/lib/ppma-dashboard/dist
install -d -o root -g root -m 0755 /opt/ppma-dashboard

# Code (from a checkout of this repository, built-pages excluded).
tar -czf - --exclude='dashboard/.cache' --exclude='dashboard/dist' --exclude='dashboard/.sync' \
    dashboard | ssh ppma-ci-cn 'tar -C /opt/ppma-dashboard -xzf -'

# Credential: a token that can read the private repository.
printf 'GITHUB_TOKEN=%s\nGSB_ALLOW_PRIVATE=1\n' "$TOKEN" |
    ssh ppma-ci-cn 'umask 027; cat > /etc/ppma-dashboard.env; chown root:ppma-dash /etc/ppma-dashboard.env; chmod 0640 /etc/ppma-dashboard.env'

# Optional but recommended once: seed the history so the trend cards are not empty.
scp dashboard/.cache/Jianyu010_PPMA/history.json ppma-ci-cn:/var/lib/ppma-dashboard/history.json

install -m 0644 *.service *.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now ppma-dashboard.service ppma-dashboard-collect.timer
systemctl start ppma-dashboard-collect.service   # first snapshot, a few minutes

# nginx: the default server listens on port 80, which is already taken here.
sed -i 's/listen       80;/listen       127.0.0.1:8089;/; s/listen       \[::\]:80;/listen       [::1]:8089;/' /etc/nginx/nginx.conf
install -m 0644 nginx-ppma-dashboard.conf /etc/nginx/conf.d/ppma-dashboard.conf
htpasswd -c /etc/nginx/ppma-dashboard.htpasswd ppma
chown root:nginx /etc/nginx/ppma-dashboard.htpasswd
chmod 0640 /etc/nginx/ppma-dashboard.htpasswd
nginx -t && systemctl enable --now nginx && systemctl reload nginx
```

## Updating the code

Re-run the `tar | ssh` line above, then `systemctl restart ppma-dashboard.service`; the next
collection (or `systemctl start ppma-dashboard-collect.service`) rebuilds `dist`.

## Watching it

```bash
systemctl status ppma-dashboard.service ppma-dashboard-collect.timer
journalctl -u ppma-dashboard-collect.service -n 50 --no-pager
curl -u ppma:… http://127.0.0.1:8088/data/snapshot.json | python3 -c 'import json,sys; print(json.load(sys.stdin)["generated_at"])'
```

## Limits

- Basic auth over plain HTTP protects the page but not the credentials in transit. Put a TLS
  terminator (a domain with a certificate, or a tunnel) in front before sharing the URL widely.
- One token does collection and the two dispatch buttons; the only write either makes is a
  `workflow_dispatch` on `Jianyu010/PPMA` (never a file, ref, issue or PR). It needs `repo` scope,
  which is what the collector already uses.
- Pressing a button spends CI and, for the Weekly lane, model quota on the host's runners; the
  card asks for a second confirmation before it dispatches.
- The host's security group has to allow the port (8088) for readers outside the VPC.
