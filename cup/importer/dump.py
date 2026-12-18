"""Read a MariaDB/MySQL dump (as produced by mysqldump) into an in-memory SQLite database.

Only used by the Zuluru import. Columns are untyped; values keep their dump types.
"""

import re
import sqlite3

SKIP_TABLES = {"sessions"}  # huge and useless


def parse_values(s, i):
    """Parse a sequence of (..),(..) starting at s[i]; return the rows."""
    n = len(s)
    rows = []
    while i < n:
        while i < n and s[i] in ' ,\n\r\t':
            i += 1
        if i >= n or s[i] == ';':
            break
        assert s[i] == '(', (s[i:i+50])
        i += 1
        row = []
        while True:
            c = s[i]
            if c == "'":
                i += 1
                buf = []
                while True:
                    c = s[i]
                    if c == '\\':
                        nxt = s[i+1]
                        buf.append({'n': '\n', 'r': '\r', 't': '\t', '0': '\0', 'Z': '\x1a'}.get(nxt, nxt))
                        i += 2
                    elif c == "'":
                        if s[i+1] == "'":
                            buf.append("'"); i += 2
                        else:
                            i += 1; break
                    else:
                        j = i
                        while s[j] not in "\\'":
                            j += 1
                        buf.append(s[i:j]); i = j
                row.append(''.join(buf))
            else:
                j = i
                while s[j] not in ',)':
                    j += 1
                tok = s[i:j].strip()
                i = j
                if tok.upper() == 'NULL':
                    row.append(None)
                else:
                    try:
                        row.append(int(tok))
                    except ValueError:
                        try:
                            row.append(float(tok))
                        except ValueError:
                            row.append(tok)
            if s[i] == ',':
                i += 1
                continue
            if s[i] == ')':
                i += 1
                break
        rows.append(row)
    return rows



def load_dump(path) -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    cols: dict[str, list[str]] = {}
    current, lines = None, []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if current is not None:
                lines.append(line)
                if line.startswith(")"):
                    body = "".join(lines)
                    cols[current] = re.findall(r"^\s+`([^`]+)`", body, re.M)
                    db.execute('CREATE TABLE "%s" (%s)' % (current, ",".join('"%s"' % c for c in cols[current])))
                    current = None
                continue
            m = re.match(r"CREATE TABLE `([^`]+)`", line)
            if m:
                current, lines = m.group(1), [line]
                continue
            m = re.match(r"INSERT INTO `([^`]+)` VALUES", line)
            if m:
                table = m.group(1)
                stmt = [line]
                while not stmt[-1].rstrip().endswith(";"):
                    stmt.append(next(f))
                if table in SKIP_TABLES:
                    continue
                rows = parse_values("".join(stmt), m.end())
                marks = ",".join("?" * len(cols[table]))
                db.executemany('INSERT INTO "%s" VALUES (%s)' % (table, marks), rows)
    return db
