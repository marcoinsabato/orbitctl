# orbitctl

Run your own web server like a hosting panel, with every change in git.

> Work in progress: the code is being prepared for its first public release.
> Messages and docs are still partly in Italian.

`orbit` manages one Ubuntu 24.04 server and the sites on it (Laravel, plain PHP,
static, Next.js): nginx, PHP-FPM pools, supervisor workers, cron, certificates,
deploy keys, MySQL, Redis, backups with restic, monitoring. Every site is a folder
of plain files in your own git repository; `orbit plan` shows what would change on
the server, `orbit apply` makes it so.

## Install

```bash
pipx install orbitctl           # the CLI: standard library only
pipx install 'orbitctl[ui]'     # with the terminal dashboard, orbit ui (Textual)
```

## License

MIT
