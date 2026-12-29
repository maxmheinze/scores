# Spital Cup scores

Scorekeeping platform for the Spital Cup, a series of one-day recreational floorball tournaments
in Vienna, running at [scores.spitalcup.at](https://scores.spitalcup.at). It replaced a customised
[Zuluru](https://github.com/Zuluru/Zuluru3) install. Interface in German and English.

- Tournament builder: groups (single/double round robin or manual), placement rounds, labelled
  playoff brackets (best-of series, play-ins, "best 3rd-placed" spots), automatic schedule on
  several rinks with drag & drop, dependent match-secretariat (duty) teams.
- Match secretariat on the phone: goals (also from penalty shots), assists, penalties, overtime, shootout, undo, reopen;
  works with bad reception (offline queue).
- Player statistics per cup: from the games, only totals entered afterwards, or none; for the last two
  the live secretariat can be replaced by entering final results;
- Log of every match secretariat change with time and user, also as PDF;
- Cup admins: rights for a single cup (all match secretariats, reopening, rosters), chosen in its basics;
- Profile pictures, scaled down on upload and shown to logged-in users only;
- Live schedule, standings with explained tie-breakers, bracket tree, final ranking, scorers.
- "My Team" page with countdowns, duties, playoff path and predictions from Elo ratings.
- Clubs persist across tournaments; each tournament has teams with their own player lists.

Stack: Django 5.2 (Python 3.12), SQLite, server-rendered pages, a little plain JavaScript.
No build step, no external CDNs.

## Local testing

```
./dev.sh
```

Opens on http://localhost:8000 (and on your phone in the same Wi-Fi, address is printed).
The first start creates the Python environment, the database and a demo tournament **Testcup**
with made-up teams and players. Optionally it imports a Zuluru database dump first: set
`ZULURU_DUMP` (and `ZULURU_LOGOS` for the team logos) to their paths.

The purple **TEST** bar at the top only exists locally (`DEV_TOOLS=1`):

- **Act as**: switch between visitor, admins, each team's official and one player per team.
- **Clock**: pretend it is another time (optionally running 10× or 60× faster).
- **Simulate next N games**: plays games with random results through the real secretariat.
- **Reset Testcup**: rebuilds the demo tournament.

## Tests

```
./test.sh
```

## Layout

| Path | What |
|---|---|
| `cup/engine/` | Pure logic: standings & tie-breakers, scheduling, penalties/power play, predictions |
| `cup/models/` | Database models |
| `cup/services/` | Derived state (tables, who plays where, series), builder, secretariat |
| `cup/views/`, `cup/templates/` | Pages |
| `cup/importer/` | One-off import from a Zuluru database dump |
| `devtools/` | Local testing tools (never enabled in production) |

## Deployment

`ops/` has the scripts to run it on a Linux server (nginx, gunicorn, systemd, certbot, nightly
SQLite snapshots) and to deploy from your own computer with `./ops/deploy.sh`. See
[ops/README.md](ops/README.md). Settings and secrets go into a `.env` file (see `.env.example`).

Never commit `.env`, `ops/deploy.env`, databases, dumps or uploaded files (see `.gitignore`).

## License

This program is free software: you can redistribute it and/or modify it under the terms of the
GNU Affero General Public License as published by the Free Software Foundation, version 3
([LICENSE](LICENSE)). If you run a modified version for others, you must offer them its source
code; the footer links to it (`SOURCE_URL` in `.env`).

Bundled third-party files keep their own licenses: see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
