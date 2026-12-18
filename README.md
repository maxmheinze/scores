# Spital Cup scores

Scorekeeping platform for the Spital Cup, a series of one-day recreational floorball tournaments.
Replaces the customised Zuluru install previously used at scores.spitalcup.at.

- Tournament builder: groups (single/double round robin or manual), placement rounds, labelled
  playoff brackets (best-of series, play-ins, "best 3rd-placed" spots), automatic schedule on
  several rinks with drag & drop, dependent match-secretariat (duty) teams.
- Match secretariat on the phone: goals, assists, penalties, overtime, shootout, undo, reopen;
  works with bad reception (offline queue).
- Live schedule, standings with explained tie-breakers, bracket tree, final ranking, scorers.
- "My Team" page with countdowns, duties, playoff path and for-fun predictions.
- Clubs persist across tournaments; each tournament has teams with their own player lists.

Stack: Django 5.2 (Python 3.12), SQLite, server-rendered pages, a little plain JavaScript.
No build step, no external CDNs.

## Local testing

```
./dev.sh
```

Opens on http://localhost:8000 (and on your phone in the same Wi-Fi, address is printed).
The first start imports the old Zuluru data from `../export/zuluru-db.sql` if present
and creates a demo tournament **Testcup**.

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

Never commit `.env`, databases, dumps or uploaded files (see `.gitignore`).
