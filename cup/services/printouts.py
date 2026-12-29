"""Paper fallbacks and exports: schedule and game reports (PDF), team lists (PDF), games/events (CSV).

The app is the primary way to record games. These printouts are only for when it is down: print
them before the cup, fill them in by hand, enter the results into Scores afterwards.
Texts follow the tournament language.
"""

from __future__ import annotations

import csv
import io

from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _, override
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4, A5, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from ..engine.penalties import PENALTY_REASONS, penalty_label
from ..models import Game, GameEvent, Official, Team, TeamPlayer, Tournament
from .gamelog import game_log
from .present import GameCard, game_card
from .state import TournamentState

ROWS = 14  # event rows on a game report (A5)
INK = colors.HexColor("#1d2b38")
GREY = colors.HexColor("#8a96a3")
LIGHT = colors.HexColor("#e9edf1")
LINE = colors.HexColor("#b9c2cb")

BASE = ParagraphStyle("base", fontName="Helvetica", fontSize=9, leading=11, textColor=INK)
SMALL = ParagraphStyle("small", parent=BASE, fontSize=7, leading=8.5, textColor=GREY)
BOLD = ParagraphStyle("bold", parent=BASE, fontName="Helvetica-Bold")
TITLE = ParagraphStyle("title", parent=BASE, fontName="Helvetica-Bold", fontSize=16, leading=19)
TEAM = ParagraphStyle("team", parent=BASE, fontName="Helvetica-Bold", fontSize=12, leading=14)
TEAM_R = ParagraphStyle("team_r", parent=TEAM, alignment=TA_RIGHT)
CENTER = ParagraphStyle("center", parent=BASE, alignment=TA_CENTER)


def _lang(t: Tournament) -> str:
    return t.language or "de"


def _p(text, style=BASE) -> Paragraph:
    from django.utils.html import escape

    return Paragraph(escape(str(text)), style)


def _local(dt):
    return timezone.localtime(dt) if dt else None


def _cards(t: Tournament):
    state = TournamentState(t)
    games = [g for g in state.games if g.status != Game.CANCELLED]
    games.sort(key=lambda g: (g.start is None, g.start or timezone.now(), g.rink.order if g.rink else 0, g.id))
    return state, [(g, game_card(state, g)) for g in games]


def _footer(text):
    def draw(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(GREY)
        canvas.drawString(doc.leftMargin, 6 * mm, text)
        canvas.drawRightString(doc.pagesize[0] - doc.rightMargin, 6 * mm, str(doc.page))
        canvas.restoreState()
    return draw


# --- schedule --------------------------------------------------------------------------------


def schedule_pdf(t: Tournament) -> bytes:
    with override(_lang(t)):
        _state, cards = _cards(t)
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                                topMargin=12 * mm, bottomMargin=12 * mm, title=f"{_('Schedule')} {t.name}")
        head = [_("Time"), _("Rink"), _("Game"), _("Home"), _("Away"), _("Match secretariat"), _("Referees"),
                _("Result")]
        scorers = _("Scorer points")
        scorers_hint = _("No.: goals+assists, e.g. 12: 2+1, 7: 0+1")
        rows = [[_p(h, BOLD) for h in head] + [Paragraph(
            f"<b>{_esc(scorers)}</b><br/><font size=7 color='#8a96a3'>{_esc(scorers_hint)}</font>", BASE)]]
        style = [
            ("BACKGROUND", (0, 0), (-1, 0), LIGHT),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LINEBELOW", (0, 0), (-1, 0), 0.8, INK),
            ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("BOX", (-2, 1), (-2, -1), 0.4, LINE),
        ]
        widths = [14, 16, 30, 40, 40, 30, 28, 18, 0]
        widths[-1] = (landscape(A4)[0] - 24 * mm) / mm - sum(widths)
        last_start = "first"
        for g, c in cards:
            if g.start != last_start and len(rows) > 1:
                style.append(("LINEABOVE", (0, len(rows)), (-3, len(rows)), 0.8, INK))
            style.append(("LINEBELOW", (0, len(rows)), (-1, len(rows)), 0.3, LINE))
            last_start = g.start
            start = _local(g.start)
            rows.append([
                _p(start.strftime("%H:%M") if start else "–", BOLD),
                _p(g.rink.name if g.rink else ""),
                Paragraph(f"<b>{_esc(g.code)}</b><br/><font size=7 color='#8a96a3'>{_esc(c.label)}</font>", BASE),
                _team_cell(c.home),
                _team_cell(c.away),
                _p(c.duty or ""),
                _p(g.referee or ""),
                _p(":", CENTER),
                _scorer_lines(c, (widths[-1] - 4) * mm),
            ])
        if len(rows) == 1:
            rows.append([_p(_("No games yet."))] + [""] * 8)
        table = Table(rows, colWidths=[w * mm for w in widths], repeatRows=1)
        table.setStyle(TableStyle(style))
        day = date_format(t.date, "l, j. F Y") if t.date else ""
        story = [
            Paragraph(f"{_esc(_('Schedule'))} · {_esc(t.name)}", TITLE),
            _p(" · ".join(x for x in (day, t.venue) if x), SMALL),
            Spacer(1, 4 * mm), table,
        ]
        doc.build(story, onFirstPage=_footer(""), onLaterPages=_footer(""))
        return buf.getvalue()


def _esc(text) -> str:
    from django.utils.html import escape

    return escape(str(text or ""))


def _scorer_lines(c, width: float) -> Table:
    """One write-in line per team for a simple tally of scorer points (no full event data)."""
    def short(side, fallback):
        return side.team.short if side.team else fallback

    lines = Table([[_p(short(c.home, _("H")), SMALL), ""], [_p(short(c.away, _("A")), SMALL), ""]],
                  colWidths=[11 * mm, width - 11 * mm], rowHeights=[6 * mm, 6 * mm])
    lines.setStyle(TableStyle([
        ("LINEBELOW", (1, 0), (1, -1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
    ]))
    return lines


def _team_cell(side):
    if side.team:
        return _p(side.name, BOLD)
    # not known yet: show where the team comes from, leave room to write the name
    return Paragraph(f"<font color='#8a96a3'>{_esc(side.label)}</font>", BASE)


# --- game reports ----------------------------------------------------------------------------


def scoresheets_pdf(t: Tournament, base_url: str, game_ids: list[int] | None = None) -> bytes:
    """A5, one page per game. `base_url` (e.g. https://scores.spitalcup.at) for the QR codes."""
    with override(_lang(t)):
        _state, cards = _cards(t)
        if game_ids is not None:
            cards = [(g, c) for g, c in cards if g.id in game_ids]
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=A5, leftMargin=9 * mm, rightMargin=9 * mm, topMargin=8 * mm,
                                bottomMargin=11 * mm, title=f"{_('Game reports')} {t.name}")
        width = A5[0] - 18 * mm
        story = []
        for i, (g, c) in enumerate(cards):
            if i:
                story.append(PageBreak())
            story += _scoresheet(t, g, c, width, base_url)
        if not story:
            story = [_p(_("No games yet."))]
        doc.build(story, onFirstPage=_footer(""), onLaterPages=_footer(""))
        return buf.getvalue()


def _qr(url: str, size: float) -> Drawing:
    widget = QrCodeWidget(url, barLevel="M")
    x1, y1, x2, y2 = widget.getBounds()
    d = Drawing(size, size, transform=[size / (x2 - x1), 0, 0, size / (y2 - y1), 0, 0])
    d.add(widget)
    return d


def _scoresheet(t: Tournament, g: Game, c, width: float, base_url: str) -> list:
    rules = g.rules
    start = _local(g.start)
    when = " · ".join(x for x in (
        date_format(start, "D j.n.") + " " + start.strftime("%H:%M") if start else "", g.rink.name if g.rink else "")
        if x)
    qr_size = 20 * mm
    url = base_url.rstrip("/") + f"/manage/game/{g.id}/"
    head = Table([[
        [Paragraph(f"{_esc(t.name)} · {_esc(_('Game report'))}", SMALL),
         Paragraph(f"<b>{_esc(g.code)}</b>  <font size=9>{_esc(c.label)}</font>", TITLE),
         _p(when, BASE)],
        [_qr(url, qr_size)],
    ]], colWidths=[width - qr_size - 2 * mm, qr_size + 2 * mm])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("ALIGN", (1, 0), (1, 0), "RIGHT")]))

    def team(side, style):
        if side.team:
            return [Paragraph(_esc(side.name), style)]
        return [Paragraph(f"<font color='#8a96a3' size=8>{_esc(side.label)}</font>", style), Spacer(1, 4 * mm)]

    box = 13 * mm
    teams = Table([[team(c.home, TEAM), "", ":", "", team(c.away, TEAM_R)],
                   [_p(_("Home"), SMALL), "", "", "", Paragraph(_esc(_("Away")), ParagraphStyle(
                       "sr", parent=SMALL, alignment=TA_RIGHT))]],
                  colWidths=[(width - 2 * box - 6 * mm) / 2, box, 6 * mm, box, (width - 2 * box - 6 * mm) / 2],
                  rowHeights=[box, None])
    teams.setStyle(TableStyle([
        ("BOX", (1, 0), (1, 0), 1, INK), ("BOX", (3, 0), (3, 0), 1, INK),
        ("VALIGN", (0, 0), (-1, 0), "MIDDLE"), ("ALIGN", (2, 0), (2, 0), "CENTER"),
        ("FONT", (2, 0), (2, 0), "Helvetica-Bold", 16),
        ("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2),
    ]))

    decided = []
    if rules.overtime or rules.shootout:
        decided = [_("Regulation")] + ([_("Overtime")] if rules.overtime else []) + \
            ([_("Shootout")] if rules.shootout else [])
    line = "_" * 10
    info_rows = [
        [_p(_("Match secretariat"), SMALL), _p(c.duty or "", BOLD), _p(_("Referees"), SMALL), _p(g.referee or line)],
        [_p(_("Actual start"), SMALL), _p(line), _p(_("End"), SMALL), _p(line)],
    ]
    if decided:
        info_rows.append([_p(_("Decided in"), SMALL), _tick_boxes(decided), "", ""])
    info = Table(info_rows, colWidths=[width * .2, width * .32, width * .2, width * .28])
    info_style = [("VALIGN", (0, 0), (-1, -1), "BOTTOM"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                  ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]
    if decided:
        info_style.append(("SPAN", (1, 2), (3, 2)))
    info.setStyle(TableStyle(info_style))

    # chronological event list: circle H/G and Tor/Strafe
    goal, pen = _("Goal"), _("Penalty")
    head_row = [_p(_("Time"), BOLD), _p(_("Team"), BOLD), _p(_("Event"), BOLD), _p(_("No."), BOLD),
                _p(_("Assist no. / penalty, reason"), BOLD)]
    hint = ParagraphStyle("hint", parent=BASE, textColor=LINE, alignment=TA_CENTER, fontSize=8)
    home_letter, away_letter = _("H"), _("A")  # circle one: home / away
    rows = [head_row] + [["", Paragraph(f"{_esc(home_letter)}   {_esc(away_letter)}", hint),
                          Paragraph(f"{_esc(goal)}  {_esc(pen)}", hint), "", ""] for _i in range(ROWS)]
    events = Table(rows, colWidths=[width * .14, width * .14, width * .24, width * .1, width * .38],
                   rowHeights=[None] + [6.2 * mm] * ROWS, repeatRows=1)
    events.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), LIGHT), ("GRID", (0, 0), (-1, -1), 0.4, LINE),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, INK), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))

    unit = _("min")
    periods = f"{rules.periods} × {rules.period_minutes} {unit}" if rules.periods > 1 else \
        f"{rules.period_minutes} {unit}"
    if rules.effective_time:
        periods += " " + _("(stopped time)")
    facts = [_("Game time") + ": " + periods,
             _("Minor %(m)s, major %(M)s, personal %(p)s min") % {
                 "m": rules.minor_minutes, "M": rules.major_minutes, "p": rules.personal_minutes},
             _("Penalties running at once") + f": {rules.simultaneous_penalties}"]
    signatures = Table([[_p(_("Signature match secretariat"), SMALL), "", _p(_("Signature referees"), SMALL)]],
                       colWidths=[width * .48, width * .04, width * .48], rowHeights=[9 * mm])
    signatures.setStyle(TableStyle([("LINEABOVE", (0, 0), (0, 0), 0.6, INK), ("LINEABOVE", (2, 0), (2, 0), 0.6, INK),
                                    ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    return [head, Spacer(1, 3 * mm), teams, Spacer(1, 2 * mm), info, Spacer(1, 2 * mm), events,
            Spacer(1, 1.5 * mm), _p(" · ".join(facts), SMALL),
            Spacer(1, 5 * mm), signatures]


def game_log_pdf(card: GameCard) -> bytes:
    """Match secretariat log of one game (A4), in the language of whoever downloads it."""
    g, t = card.game, card.game.tournament
    clock_style = ParagraphStyle("clock", parent=BASE, textColor=GREY)
    start, began, ended = _local(g.start), _local(g.started_at), _local(g.ended_at)
    score = f"{g.home_score}:{g.away_score}" if g.has_score and (card.is_final or card.is_live) else "–"
    if card.is_final and g.result_type != "reg":
        score += f" ({g.get_result_type_display()})"
    finalizer = g.finalized_by.display_name if card.is_final and g.finalized_by else "–"
    facts = [
        (_("Result"), score, _("Status"), g.get_status_display()),
        (_("Scheduled start"), start.strftime("%d.%m.%Y %H:%M") if start else "–", _("Rink"), g.rink.name if g.rink else "–"),
        (_("Actual start"), began.strftime("%H:%M:%S") if began else "–", _("End"), ended.strftime("%H:%M:%S") if ended else "–"),
        (_("Match secretariat"), card.duty or "–", _("Referees"), g.referee or "–"),
        (_("Result confirmed by"), finalizer, "", ""),
    ]
    buf = io.BytesIO()
    title = f"{_('Match secretariat log')} {g.code} {t.name}"
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm,
                            bottomMargin=14 * mm, title=title)
    width = A4[0] - 32 * mm
    info = Table([[_p(a, SMALL), _p(b, BOLD), _p(c, SMALL), _p(d, BOLD)] for a, b, c, d in facts],
                 colWidths=[width * .2, width * .34, width * .16, width * .3])
    info.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                              ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5)]))
    rows = [[_p(h, BOLD) for h in (_("Time"), _("Game time"), _("Change"), _("Score"), _("User"))]]
    for line in game_log(g):
        style = clock_style if line.minor else BASE
        text = f"<strike>{_esc(line.text)}</strike>" if line.removed else _esc(line.text)
        rows.append([_p(_local(line.at).strftime("%d.%m. %H:%M:%S" if line.other_day else "%H:%M:%S"), style), _p(line.clock, style),
                     Paragraph(text, style), _p(line.score, style), _p(line.user, style)])
    if len(rows) == 1:
        rows.append(["", "", _p(_("No changes recorded.")), "", ""])
    table = Table(rows, colWidths=[width * .15, width * .11, width * .42, width * .12, width * .2], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), LIGHT), ("LINEBELOW", (0, 0), (-1, 0), 0.8, INK),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story = [Paragraph(f"{_esc(t.name)} · {_esc(_('Match secretariat log'))}", SMALL),
             Paragraph(f"{_esc(card.home.name)} – {_esc(card.away.name)}", TITLE),
             _p(" · ".join(x for x in (g.code, card.label) if x)), Spacer(1, 3 * mm), info, Spacer(1, 4 * mm), table]
    doc.build(story, onFirstPage=_footer(""), onLaterPages=_footer(""))
    return buf.getvalue()


def _tick_boxes(labels: list[str]) -> Table:
    """Empty squares to tick, each followed by its label."""
    cells, widths, style = [], [], [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                    ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]
    for label in labels:
        style.append(("BOX", (len(cells), 0), (len(cells), 0), 0.8, INK))
        cells += ["", _p(label)]
        widths += [3.2 * mm, len(label) * 1.9 * mm + 5 * mm]
    table = Table([cells], colWidths=widths, rowHeights=[3.2 * mm], hAlign="LEFT")
    table.setStyle(TableStyle(style + [("LEFTPADDING", (1, 0), (-1, 0), 4)]))
    return table


# --- team lists ------------------------------------------------------------------------------


def rosters_pdf(t: Tournament) -> bytes:
    with override(_lang(t)):
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                                bottomMargin=14 * mm, title=f"{_('Teams')} {t.name}")
        width = A4[0] - 36 * mm
        teams = sorted(Team.objects.filter(tournament=t).select_related("club"), key=lambda x: x.display_name)
        officials = {}
        for o in Official.objects.filter(tournament=t).select_related("user__person"):
            officials.setdefault(o.team_id, []).append(o.user.person.full_name if hasattr(o.user, "person")
                                                       else o.user.username)
        story = []
        for i, team in enumerate(teams):
            if i:
                story.append(PageBreak())
            story += [Paragraph(f"{_esc(t.name)} · {_esc(_('Players'))}", SMALL),
                      Paragraph(_esc(team.display_name), TITLE), Spacer(1, 2 * mm)]
            if officials.get(team.id):
                story.append(_p(_("Officials") + ": " + ", ".join(sorted(officials[team.id])), BASE))
            story.append(Spacer(1, 3 * mm))
            rows = [[_p(_("No."), BOLD), _p(_("Name"), BOLD), _p(_("Note"), BOLD)]]
            for tp in TeamPlayer.objects.filter(team=team).select_related("person"):
                rows.append([_p(tp.number if tp.number is not None else "", BOLD), _p(tp.person.full_name),
                             _p(tp.note)])
            rows += [["", "", ""] for _i in range(6)]  # room for late additions
            table = Table(rows, colWidths=[width * .12, width * .58, width * .3], rowHeights=[None] + [7 * mm] * (len(rows) - 1),
                          repeatRows=1)
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), LIGHT), ("LINEBELOW", (0, 0), (-1, 0), 0.8, INK),
                ("LINEBELOW", (0, 1), (-1, -1), 0.3, LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]))
            story.append(table)
        if not story:
            story = [_p(_("No teams yet."))]
        doc.build(story, onFirstPage=_footer(""), onLaterPages=_footer(""))
        return buf.getvalue()


# --- CSV -------------------------------------------------------------------------------------


def _csv(rows: list[list]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")  # ";" opens directly in Excel with German settings
    writer.writerows(rows)
    return ("﻿" + out.getvalue()).encode("utf-8")  # BOM: Excel reads umlauts correctly


def games_csv(t: Tournament) -> bytes:
    with override(_lang(t)):
        _state, cards = _cards(t)
        rows = [[_("Code"), _("Date"), _("Time"), _("Rink"), _("Round"), _("Home"), _("Away"),
                 _("Match secretariat"), _("Referees"), _("Status"), _("Goals home"), _("Goals away"),
                 _("Decided in")]]
        result_names = dict(Game.RESULT_TYPES)
        status_names = dict(Game.STATUSES)
        for g, c in cards:
            start = _local(g.start)
            rows.append([g.code, start.strftime("%Y-%m-%d") if start else "", start.strftime("%H:%M") if start else "",
                         g.rink.name if g.rink else "", c.label, c.home.name, c.away.name, c.duty or "",
                         g.referee, str(status_names.get(g.status, g.status)),
                         "" if g.home_score is None else g.home_score, "" if g.away_score is None else g.away_score,
                         str(result_names.get(g.result_type, "")) if g.is_final else ""])
        return _csv(rows)


def events_csv(t: Tournament) -> bytes:
    with override(_lang(t)):
        lang = 1 if _lang(t).startswith("de") else 0
        rows = [[_("Game"), _("Phase"), _("Time"), _("Team"), _("Event"), _("Player"), _("No."), _("Assist"),
                 _("Penalty"), _("Reason"), _("Strength")]]
        numbers = dict(((tp.team_id, tp.person_id), tp.number) for tp in TeamPlayer.objects.filter(team__tournament=t))
        phases = dict(Game.PHASES)
        events = (GameEvent.objects.filter(game__tournament=t, deleted_at__isnull=True)
                  .select_related("game", "team", "player", "assist")
                  .order_by("game__start", "game__id", "phase", "seconds", "created_at"))
        rules_cache = {}
        for e in events:
            r = rules_cache.setdefault(e.game_id, e.game.rules)
            rows.append([
                e.game.code, str(phases.get(e.phase, e.phase)), e.clock or "", e.team.display_name if e.team else "",
                (f"{_('Goal')} ({_('Penalty shot')})" if e.penalty_shot else _("Goal"))
                if e.kind == GameEvent.GOAL else _("Penalty"),
                e.player.full_name if e.player else "", numbers.get((e.team_id, e.player_id), "") if e.player else "",
                e.assist.full_name if e.assist else "",
                penalty_label(e.penalty_type, lang, r.minor_minutes, r.major_minutes, r.personal_minutes)
                if e.penalty_type else "",
                PENALTY_REASONS.get(e.penalty_reason, ("", ""))[lang] if e.penalty_reason else "",
                (e.strength or "").upper(),
            ])
        return _csv(rows)
