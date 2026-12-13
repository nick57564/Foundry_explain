"""AI-103 gids: doet de stappen per oefenvraag voor in een echt Edge-venster.

Start:  python gids.py
Er gaat een Edge-venster open met de lijst van vragen. Klik op een vraag en
druk bij elke stap op Volgende. Inloggen doe je zelf; het programma typt nooit een
wachtwoord en klikt nooit op knoppen die iets aanmaken, opslaan of verwijderen.
"""
import json
import os
import queue
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
DATA = json.loads((HERE / "vragen.json").read_text("utf-8"))
BLOCKS = DATA["B"]
QUESTIONS = {q["n"]: q for q in DATA["questions"]}
PORT = 8765
PROFILE = Path(os.environ.get("LOCALAPPDATA", str(HERE))) / "ai103-gids-profiel"

GO_HOSTS = ("ai.azure.com", "portal.azure.com", "documentintelligence.ai.azure.com",
            "contentunderstanding.ai.azure.com", "contentsafety.cognitive.azure.com",
            "learn.microsoft.com")
# Knoppen waar de gids nooit zelf op klikt: die maken, wijzigen of verwijderen iets.
DENY = re.compile(r"\b(create|deploy|save|submit|delete|assign|run analysis|run workflow|"
                  r"add connection|add control|add agents|add models|review \+)\b", re.I)
SAFE = {"create a resource", "create guardrail", "deploy models"}
CLICK_VERBS = ("klik", "kies", "open", "ga ")
# Het Foundry-project dat de gids altijd kiest (deel van de naam, hoofdletters maken niet uit).
# Eigen instellingen staan in instellingen.json naast dit bestand (niet op GitHub):
# {"account": "jij@voorbeeld.com", "project": "nick"}
try:
    _CFG = json.loads((Path(__file__).with_name("instellingen.json")).read_text(encoding="utf-8"))
except Exception:
    _CFG = {}
PROJECT = os.environ.get("GIDS_PROJECT") or _CFG.get("project") or "nick"
ACCOUNT = (os.environ.get("GIDS_ACCOUNT") or _CFG.get("account") or "").strip()

cmds: "queue.Queue[tuple]" = queue.Queue()
status = {"paused": False, "n": None, "title": "", "k": 0, "N": 0, "text": "Kies links een vraag.",
          "note": "", "ans": False, "code": None, "h": None}
status_lock = threading.Lock()


# ---------- stappen opbouwen ----------
def expand(items):
    out = []
    for it in items:
        if isinstance(it, str) and it.startswith("@"):
            out += expand(BLOCKS.get(it[1:], []))
        else:
            out.append(it)
    return out


def can_click(term):
    t = term.lower().strip()
    return t in SAFE or not DENY.search(t)


def build_tour(q):
    steps = [{"text": f"Vraag {q['n']}: {q['t']}. Ik wijs elke stap aan met een rode rand. "
                      f"Druk op **Volgende**: dan klik ik en ga ik door naar de volgende stap. Inloggen doe je zelf in dit venster.",
              "terms": [], "url": None, "action": None, "ans": False}]
    key_term = None
    for it in expand(q["steps"]):
        if isinstance(it, dict):
            steps.append({"code": it["c"], "h": it.get("h"), "text": "", "terms": [],
                          "url": None, "action": None, "ans": bool(it.get("h"))})
            if it.get("h"):
                key_term = key_term or it["h"]
            continue
        ans = it.startswith("!")
        text = it[1:] if ans else it
        terms = re.findall(r"\*\*(.+?)\*\*", text)
        terms = [t for t in terms if not t.lower().startswith(("hier vul", "dit is het", "hoe kom"))]
        urls = [u.rstrip(".,)") for u in re.findall(r"https://[^\s)]+", text)]
        url = next((u for u in urls if any(h in u for h in GO_HOSTS)), None)
        low = text.lower()
        action = None
        if low.startswith("kies je project"):
            action = "project"
            text = f"Kies je project: ik neem altijd het project met **{PROJECT}** in de naam."
        elif "schakelaar" in low and "New Foundry" in terms:
            action = "toggle"
        elif low.startswith("zoek") and terms:
            action = "search"
        elif low.startswith(CLICK_VERBS) and terms:
            action = "click"
        steps.append({"text": text, "terms": terms, "url": url, "action": action, "ans": ans})
        if ans and terms and not key_term:
            key_term = terms[0]
    if q["refs"]:
        steps.append({"text": "Controle: zo staat het in de bron van Microsoft Learn."
                              + (f" Ik markeer **{key_term}** op de pagina." if key_term else ""),
                      "terms": [key_term] if key_term else [], "url": q["refs"][0],
                      "action": "find", "ans": False})
    steps.append({"text": f"Klaar met vraag {q['n']}. Het antwoord: {q['a']}",
                  "terms": [], "url": None, "action": None, "ans": True})
    # Code-vragen zonder portal: begin meteen op de Learn-pagina in plaats van een lege pagina.
    if q["refs"] and not any(s.get("url") for s in steps[1:-2]):
        steps[0]["url"] = q["refs"][0]
        steps[0]["text"] += " Dit is een code-vraag: ik open de Learn-pagina erbij."
    return steps


# ---------- overlay in de portal ----------
OVERLAY_JS = r"""
(s) => {
  let host = document.getElementById('gids-host');
  if (!host) {
    host = document.createElement('div'); host.id = 'gids-host';
    host.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:2147483647;';
    document.documentElement.appendChild(host);
    host.attachShadow({mode: 'open'});
  }
  const esc = v => String(v).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmt = t => esc(t).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>');
  let code = '';
  if (s.code) {
    code = '<pre>' + esc(s.code).split('\n').map(l => s.h && l.includes(esc(s.h)) ? '<mark>' + l + '</mark>  ← hier' : l).join('\n') + '</pre>';
  }
  host.shadowRoot.innerHTML = `<style>
    .p{width:min(460px,92vw);max-height:70vh;overflow:auto;background:#fff;color:#111;border:3px solid ${s.ans ? '#d4123a' : '#1240e0'};border-radius:12px;box-shadow:0 8px 30px rgba(0,0,0,.35);font:15px/1.45 'Segoe UI',sans-serif;padding:14px}
    .t{font-size:13px;color:#555;margin-bottom:6px}.b{display:inline-block;background:#d4123a;color:#fff;font-size:12px;font-weight:600;padding:2px 9px;border-radius:10px;margin-bottom:6px}
    pre{background:#0b1030;color:#e8ebf5;padding:10px;border-radius:8px;overflow:auto;font:12.5px/1.45 Consolas,monospace}
    mark{background:#ffd84d;color:#111;outline:2px solid #ff2e55}
    .n{color:#8a5a00;background:#fff4d6;border-radius:6px;padding:6px 8px;margin-top:8px;font-size:14px}
    .r{display:flex;gap:8px;margin-top:10px}button{font:inherit;padding:8px 14px;border-radius:8px;border:1px solid #1240e0;cursor:pointer}
    .v{background:#1240e0;color:#fff}.s{background:#fff;color:#1240e0}</style>
    <div class="p"><div class="t">AI-103 gids · vraag ${esc(s.n)} · stap ${s.k} van ${s.N}</div>
    ${s.ans ? '<div class="b">Hier zit het antwoord</div>' : ''}
    <div>${fmt(s.text || '')}</div>${code}
    ${s.note ? '<div class="n">' + fmt(s.note) + '</div>' : ''}
    <div class="r"><button class="v" id="v">Volgende</button><button class="s" id="x">Stop</button></div></div>`;
  host.shadowRoot.getElementById('v').onclick = () => { window.__gids = 'next'; };
  host.shadowRoot.getElementById('x').onclick = () => { window.__gids = 'stop'; };
}
"""
MARK_JS = """(e, [label, spot]) => {
  e.scrollIntoView({block:'center', inline:'center'});
  e.setAttribute('data-gids','1');
  e.style.outline='4px solid #ff2e55'; e.style.outlineOffset='3px'; e.style.borderRadius='4px';
  if (spot) { e.style.boxShadow='0 0 0 9999px rgba(0,0,0,.38)'; e.style.position = getComputedStyle(e).position==='static' ? 'relative' : getComputedStyle(e).position; e.style.zIndex='2147483000'; }
  const r = e.getBoundingClientRect(), d = e.ownerDocument;
  const tag = d.createElement('div'); tag.setAttribute('data-gids-tag','1'); tag.textContent = label;
  tag.style.cssText = 'position:fixed;z-index:2147483646;background:#ff2e55;color:#fff;font:600 13px Segoe UI,sans-serif;padding:4px 10px;border-radius:12px;box-shadow:0 2px 8px rgba(0,0,0,.3);pointer-events:none;white-space:nowrap';
  tag.style.left = Math.max(4, Math.min(r.left, d.documentElement.clientWidth - 200)) + 'px';
  tag.style.top = (r.top > 34 ? r.top - 32 : r.bottom + 8) + 'px';
  d.body.appendChild(tag);
}"""
CLEAR_JS = """() => { document.querySelectorAll('[data-gids]').forEach(e => {
  e.style.outline=''; e.style.outlineOffset=''; e.style.boxShadow=''; e.style.zIndex=''; e.removeAttribute('data-gids'); });
  document.querySelectorAll('[data-gids-tag]').forEach(t => t.remove()); }"""


class Guide:
    def __init__(self, ctx):
        self.ctx = ctx
        self.page = None
        self.state = None

    def tour_page(self):
        if self.page is None or self.page.is_closed():
            self.page = self.ctx.new_page()
        self.page.bring_to_front()
        return self.page

    def set_status(self, **kw):
        with status_lock:
            status.update(kw)
        self.state = dict(status)
        self.draw()

    def draw(self):
        if not self.page or self.page.is_closed() or not self.state:
            return
        if "login." in self.page.url:  # niets op de inlogpagina zetten
            return
        try:
            self.page.evaluate(OVERLAY_JS, self.state)
        except Exception:
            pass

    def find(self, term, exact_first=True, wait=6.0):
        end = time.time() + wait
        while time.time() < end:
            for fr in self.page.frames:
                cands = []
                for role in ("button", "link", "tab", "menuitem", "option", "treeitem"):
                    cands.append(fr.get_by_role(role, name=term, exact=True))
                cands.append(fr.get_by_text(term, exact=True))
                if not exact_first:
                    cands.append(fr.get_by_text(term))
                for role in ("button", "link", "tab"):
                    cands.append(fr.get_by_role(role, name=term))
                for loc in cands:
                    try:
                        for i in range(min(loc.count(), 6)):
                            el = loc.nth(i)
                            if el.is_visible():
                                return el
                    except Exception:
                        continue
            time.sleep(0.5)
        return None

    def find_re(self, part, wait=4.0):
        """Zoek een zichtbaar element waarvan de naam `part` bevat (bijv. het project)."""
        rx = re.compile(re.escape(part), re.I)
        end = time.time() + wait
        while time.time() < end:
            for fr in self.page.frames:
                for loc in (fr.get_by_role("link", name=rx), fr.get_by_role("button", name=rx),
                            fr.get_by_role("row", name=rx), fr.get_by_role("gridcell", name=rx),
                            fr.get_by_role("option", name=rx), fr.get_by_text(rx)):
                    try:
                        for i in range(min(loc.count(), 6)):
                            el = loc.nth(i)
                            if el.is_visible():
                                return el
                    except Exception:
                        continue
            time.sleep(0.5)
        return None

    def auto_sso(self):
        """Op het Microsoft-inlogscherm: klik alleen de tegel van het werkaccount dat al met
        Windows verbonden is, en 'Aangemeld blijven'. Typt nooit een wachtwoord of code."""
        p = self.page
        now = time.time()
        if now - getattr(self, "_sso_t", 0) < 2.5:
            return
        self._sso_t = now
        try:
            if p.locator("input[type=password]:visible, input[name=otc]:visible").count():
                with status_lock:
                    status["note"] = "Typ hier zelf je wachtwoord of code (dat doe ik nooit). Daarna gaat de gids vanzelf verder."
                return
            for name in ("Yes", "Ja"):
                btn = p.get_by_role("button", name=name, exact=True)
                if btn.count() and btn.first.is_visible() and p.get_by_text(re.compile("Stay signed in|Aangemeld blijven", re.I)).count():
                    btn.first.click(timeout=4000)
                    return
            if ACCOUNT:
                # 1) accountkeuze: klik de tegel met jouw e-mailadres
                tile = p.get_by_text(ACCOUNT, exact=False)
                if tile.count() and tile.first.is_visible():
                    tile.first.click(timeout=4000)
                    return
                # 2) leeg e-mailveld: alleen het e-mailadres invullen en op Next klikken (nooit een wachtwoord)
                box = p.locator("input[type=email]:visible, input[name=loginfmt]:visible")
                if box.count() and not box.first.input_value():
                    box.first.fill(ACCOUNT)
                    nxt = p.get_by_role("button", name=re.compile("^(Next|Volgende)$", re.I))
                    if nxt.count() and nxt.first.is_visible():
                        nxt.first.click(timeout=4000)
                    else:
                        box.first.press("Enter")
                    return
                # 3) ander account in beeld: kies 'Use another account'
                other = p.get_by_text(re.compile(r"Use another account|Ander account gebruiken", re.I))
                if other.count() and other.first.is_visible():
                    other.first.click(timeout=4000)
                    return
                return
            tile = p.get_by_text(re.compile(r"Connected to Windows|Verbonden met Windows", re.I))
            if tile.count() and tile.first.is_visible():
                tile.first.click(timeout=4000)
                return
        except Exception:
            pass

    def find_switch(self, name):
        rx = re.compile(re.escape(name), re.I)
        for fr in self.page.frames:
            for loc in (fr.get_by_role("switch", name=rx), fr.get_by_role("checkbox", name=rx)):
                try:
                    if loc.count() and loc.first.is_visible():
                        return loc.first
                except Exception:
                    continue
        return None

    @staticmethod
    def is_on(el):
        try:
            v = el.get_attribute("aria-checked")
            if v is not None:
                return v == "true"
            return el.is_checked()
        except Exception:
            return True

    def clear(self):
        for fr in self.page.frames:
            try:
                fr.evaluate(CLEAR_JS)
            except Exception:
                pass

    def wait_choice(self, delay=5.0, hold=False):
        """Speelt automatisch door na `delay` seconden. Bij inloggen (hold) wacht hij op jou.
        Pauze/Verder en Stop komen uit het balkje in de browser of het bedieningsvenster."""
        paused = False
        deadline = time.time() + delay
        while True:
            try:
                c = cmds.get(timeout=0.3)
                if c[0] in ("next", "stop"):
                    return c[0]
                if c[0] == "pause":
                    paused = not paused
                    deadline = time.time() + delay
                    self.set_paused(paused)
                if c[0] == "tour":
                    cmds.put(c)
                    return "stop"
            except queue.Empty:
                pass
            if self.page.is_closed():
                return "stop"
            on_login = "login." in self.page.url
            if on_login:
                self.auto_sso()
                login = "Log in dit venster in met je eigen account. Daarna gaat de gids vanzelf verder."
                if status.get("note") != login:
                    with status_lock:
                        status["note"] = login
                hold = True
                deadline = time.time() + delay
                continue
            if hold and status.get("note", "").startswith("Log in dit venster"):
                return "next"  # inloggen is gelukt: verder
            try:
                a = self.page.evaluate("() => { const a = window.__gids; window.__gids = null; return a || null; }")
                if a in ("next", "stop"):
                    return a
                if a == "pause":
                    paused = not paused
                    deadline = time.time() + delay
                    self.set_paused(paused)
                if not self.page.evaluate("() => !!document.getElementById('gids-host')"):
                    self.draw()  # na een paginawissel opnieuw tonen
            except Exception:
                pass
            if hold and self.find("Sign in", wait=0.1) is None and ("Sign in" in status.get("note", "") or "log je in" in status.get("note", "")):
                return "next"  # ingelogd op Foundry: verder
            if not paused and not hold and time.time() >= deadline:
                return "next"

    def set_paused(self, paused):
        with status_lock:
            status["paused"] = paused
        if self.state is not None:
            self.state["paused"] = paused
        self.draw()

    def stop_requested(self):
        """Kijkt zonder te wachten of er op Stop is gedrukt (of een andere vraag is gekozen)."""
        try:
            c = cmds.get_nowait()
        except queue.Empty:
            c = None
        if c and c[0] == "tour":
            cmds.put(c)
            return True
        if c and c[0] == "stop":
            return True
        if c:
            cmds.put(c)  # Volgende tijdens het laden niet kwijtraken
        try:
            if self.page.evaluate("() => { const a = window.__gids; if (a === 'stop') { window.__gids = null; return true } return false }"):
                return True
        except Exception:
            pass
        return self.page.is_closed()

    def show(self, note, **kw):
        """Werk het balkje direct bij, zodat de tekst altijd klopt met wat er gebeurt."""
        self.set_status(note=note, **kw)

    def ensure_logged_in(self, base):
        """Blijft wachten tot je echt bent ingelogd; pas daarna gaat de rondleiding verder."""
        page = self.page
        clicked = False
        while True:
            if self.stop_requested():
                return False
            url = page.url
            if "login." in url:
                self.auto_sso()
                if not status.get("note", "").startswith("Typ hier zelf"):
                    self.show("Ik ben je aan het inloggen met je Windows-werkaccount. Vraagt Microsoft om een "
                              "wachtwoord, code of Authenticator-goedkeuring, doe dat dan zelf (dat doe ik nooit).", **base)
                time.sleep(0.6)
                continue
            if "learn.microsoft.com" in url or url.startswith("about:"):
                return True
            sign_in = self.find("Sign in", wait=1.0 if clicked else 4.0)
            if sign_in is None:
                return True  # ingelogd
            if not clicked:
                self.show("Je bent nog niet ingelogd. Ik klik nu op **Sign in**.", **base)
                try:
                    sign_in.evaluate(MARK_JS, ["Ik log je in", True])
                    page.wait_for_timeout(900)
                    self.clear()
                    sign_in.click(timeout=5000)
                except Exception:
                    pass
                clicked = True
            time.sleep(0.8)

    def goto(self, url, base):
        self.show(f"Ik open {url} … even geduld.", **base)
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
            try:
                self.page.wait_for_load_state("networkidle", timeout=12000)
            except Exception:
                pass
            self.page.wait_for_timeout(1200)
        except Exception:
            pass

    def run(self, n):
        q = QUESTIONS[n]
        steps = build_tour(q)
        page = self.tour_page()
        N = len(steps)
        for k, st in enumerate(steps, 1):
            act = st.get("action")
            base = dict(n=n, title=q["t"], k=k, N=N, text=st.get("text", ""), ans=st.get("ans", False),
                        code=st.get("code"), h=st.get("h"))
            self.clear()
            self.show("Even geduld, ik zoek waar dit op het scherm staat …", **base)
            if st.get("url"):
                self.goto(st["url"], base)
            if not self.ensure_logged_in(base):
                return self.stopped()
            found, note, skip = [], "", None
            if act == "toggle":
                sw = self.find_switch("New Foundry")
                want_on = " aan" in st["text"]
                if sw is None or self.is_on(sw) == want_on:
                    skip = "**New Foundry** staat al " + ("aan." if want_on else "uit: je zit in de oude Foundry.")
                else:
                    found.append(("New Foundry", sw))
            elif act == "project":
                el = None
                if not any(x in page.url for x in ("/resource/", "wsid=", "/projects/", "/project/")):
                    el = self.find_re(PROJECT, wait=6)
                    try:
                        if el is not None and (el.bounding_box() or {}).get("y", 999) < 70:
                            el = None
                    except Exception:
                        pass
                if el is None:
                    skip = f"Je zit al in het project **{PROJECT}**."
                else:
                    found.append((PROJECT, el))
            if act == "search" and st["terms"]:
                box = None
                for fr in page.frames:
                    for loc in (fr.get_by_role("searchbox"), fr.get_by_placeholder(re.compile("search|zoek", re.I))):
                        try:
                            if loc.count() and loc.first.is_visible():
                                box = loc.first
                                break
                        except Exception:
                            pass
                    if box:
                        break
                if box:
                    self.show(f"Ik typ **{st['terms'][0]}** in de zoekbalk …", **base)
                    box.fill(st["terms"][0])
                    box.press("Enter")
                    page.wait_for_timeout(2500)
                else:
                    note = f"Typ zelf **{st['terms'][0]}** in de zoekbalk en druk dan op **Volgende**."
            if act not in ("toggle", "project"):
                for t in st.get("terms", []):
                    el = self.find(t, exact_first=act != "find", wait=6 if act else 2.5)
                    if el:
                        found.append((t, el))
                    elif act in ("click", "find"):
                        note = note or (f"Ik zie **{t}** niet op het scherm (de portal kan er net anders uitzien). "
                                        f"Klik er zelf op als je het ziet en druk dan op **Volgende**.")
                if act == "click" and st.get("terms") and not found:
                    nxt = next((x for x in steps[k:] if x.get("terms")), None)
                    if nxt and self.find(nxt["terms"][0], wait=1.5):
                        skip = "Deze stap is al gedaan: de volgende knop staat al in beeld."
            if skip:
                self.show(skip + " Ik sla deze stap over.", **base)
                time.sleep(1.8)
                if self.stop_requested():
                    return self.stopped()
                continue
            # pas nu alles gevonden is: rode randen zetten en het balkje bijwerken
            for i, (t, el) in enumerate(found):
                if st.get("ans"):
                    label = "Hier zit het antwoord"
                elif act in ("click", "toggle", "project") and can_click(t):
                    label = (f"{i + 1}. " if len(found) > 1 else "") + "Hier klik ik bij Volgende"
                elif act == "click":
                    label = "Hier klik je zelf (ik niet)"
                elif act == "find":
                    label = "In de bron"
                else:
                    label = "Kijk hier"
                try:
                    el.evaluate(MARK_JS, [label, i == 0])
                except Exception:
                    pass
            blocked = [t for t, _ in found if not can_click(t)] if act == "click" else []
            if blocked and not note:
                note = ("Op **" + "**, **".join(blocked) + "** klik ik bewust niet: die knop maakt of wijzigt iets in Azure. "
                        "Dit is de plek; klik er alleen zelf op als je het echt wilt.")
            clickable = [(t, el) for t, el in found if can_click(t)] if act in ("click", "toggle", "project") else []
            if clickable and not note:
                note = "Druk op **Volgende**, dan klik ik op " + ", ".join(f"**{t}**" for t, _ in clickable) + "."
            self.show(note, **base)
            if self.wait_choice(delay=float("inf"), hold=False) == "stop":
                return self.stopped()
            if clickable:
                self.clear()
                for t, el in clickable:
                    self.show(f"Ik klik op **{t}** …", **base)
                    try:
                        el.click(timeout=5000)
                        try:
                            page.wait_for_load_state("networkidle", timeout=8000)
                        except Exception:
                            pass
                        page.wait_for_timeout(1000)
                    except Exception:
                        pass
        self.clear()
        self.set_status(n=None, k=0, N=0, text=f"Vraag {n} is klaar. Kies de volgende vraag.", note="", ans=False, code=None, h=None)

    def stopped(self):
        self.clear()
        self.set_status(n=None, k=0, N=0, text="Gestopt. Kies links een vraag.", note="", ans=False, code=None, h=None)


# ---------- bedieningsvenster (lokale webpagina) ----------
CONTROL_HTML = """<!DOCTYPE html><html lang="nl"><head><meta charset="utf-8"><title>AI-103 gids</title>
<style>body{margin:0;font:15px/1.5 'Segoe UI',sans-serif;background:#fff;color:#111}
header{background:#1240e0;color:#fff;padding:14px 20px}h1{margin:0;font-size:24px}
main{display:grid;grid-template-columns:minmax(0,420px) minmax(0,1fr);gap:16px;padding:16px 20px}
ul{list-style:none;margin:0;padding:0;border:1px solid #d5dcf3;border-radius:10px;max-height:80vh;overflow:auto}
li button{all:unset;box-sizing:border-box;display:flex;gap:8px;width:100%;padding:9px 12px;border-bottom:1px solid #e3e8f7;cursor:pointer}
li button:hover{background:#eef2ff}.nr{width:28px;color:#555;font-weight:600}.f{margin-left:auto;background:#c4122f;color:#fff;font-size:12px;border-radius:9px;padding:1px 7px;height:fit-content}
#st{background:#eef2ff;border-radius:12px;padding:16px}#st .ans{color:#c4122f;font-weight:600}
.r button{font:inherit;padding:9px 16px;border-radius:8px;border:1px solid #1240e0;background:#1240e0;color:#fff;margin-right:8px;cursor:pointer}
.r button.s{background:#fff;color:#1240e0}pre{background:#0b1030;color:#e8ebf5;padding:10px;border-radius:8px;overflow:auto}
.chips button{font:inherit;padding:5px 12px;border-radius:16px;border:1px solid #1240e0;background:#fff;color:#1240e0;margin:0 6px 8px 0;cursor:pointer}
.chips button.on{background:#1240e0;color:#fff}</style></head><body>
<header><h1>AI-103 gids</h1>Klik op een vraag. In het tabblad ernaast wijs ik elke stap aan; met Volgende ga je door.</header>
<main><section><ul id="l"></ul></section>
<section id="st"></section></main>
<script>
const Q=__DATA__;let only=false;
const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function list(){document.getElementById('l').innerHTML=Q.map(q=>`<li><button data-n="${q.n}"><span class="nr">${q.n}</span><span>${esc(q.t)}</span></button></li>`).join('')}
document.getElementById('l').onclick=e=>{const b=e.target.closest('button');if(b)fetch('/tour?n='+b.dataset.n,{method:'POST'})};
async function poll(){try{const s=await (await fetch('/status')).json();
document.getElementById('st').innerHTML=(s.n?`<p>Vraag ${s.n} · stap ${s.k} van ${s.N}</p><h2>${esc(s.title)}</h2>`:'<h2>AI-103 gids</h2>')+
`<p class="${s.ans?'ans':''}">${s.ans?'Hier zit het antwoord: ':''}${esc(s.text).replace(/\\*\\*(.+?)\\*\\*/g,'<b>$1</b>')}</p>`+
(s.code?'<pre>'+esc(s.code)+'</pre>':'')+(s.note?`<p><i>${esc(s.note).replace(/\\*\\*(.+?)\\*\\*/g,'<b>$1</b>')}</i></p>`:'')+
(s.n?'<div class="r"><button id="nx">Volgende</button><button class="s" id="sp">Stop</button></div>':'');
const nx=document.getElementById('nx');if(nx){nx.onclick=()=>fetch('/next',{method:'POST'});document.getElementById('sp').onclick=()=>fetch('/stop',{method:'POST'})}}catch(e){}
setTimeout(poll,800)}
list();poll();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, ctype="application/json"):
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = urlparse(self.path)
        if p.path == "/start":
            try:
                n = int(parse_qs(p.query)["n"][0])
            except Exception:
                n = 0
            if n in QUESTIONS:
                if status["n"]:
                    cmds.put(("stop",))
                cmds.put(("tour", n))
                msg = f"De gids doet vraag {n} nu voor in het Edge-venster. Je kunt dit tabblad sluiten."
            else:
                msg = "Onbekende vraag."
            return self.send(f"<!DOCTYPE html><meta charset=utf-8><title>AI-103 gids</title><p style='font:18px Segoe UI;padding:30px'>{msg}</p>", "text/html")
        if p.path == "/status":
            with status_lock:
                self.send(json.dumps(status))
        else:
            lite = [{"n": q["n"], "t": q["t"], "fout": q["fout"]} for q in DATA["questions"]]
            self.send(CONTROL_HTML.replace("__DATA__", json.dumps(lite).replace("<", "\\u003c")), "text/html")

    def do_POST(self):
        p = urlparse(self.path)
        if p.path == "/tour":
            try:
                n = int(parse_qs(p.query)["n"][0])
            except Exception:
                return self.send('{"ok":false}')
            if n in QUESTIONS:
                if status["n"]:
                    cmds.put(("stop",))
                cmds.put(("tour", n))
        elif p.path in ("/next", "/stop", "/pause"):
            cmds.put((p.path[1:],))
        self.send('{"ok":true}')


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    PROFILE.mkdir(parents=True, exist_ok=True)
    print(f"AI-103 gids draait. Bedieningsvenster: http://127.0.0.1:{PORT}  (stop met Ctrl+C)")
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            str(PROFILE), channel="msedge", headless=os.environ.get("GIDS_HEADLESS") == "1", no_viewport=True,
            bypass_csp=True, args=["--start-maximized"])
        ctrl = ctx.pages[0] if ctx.pages else ctx.new_page()
        ctrl.goto(f"http://127.0.0.1:{PORT}/")
        guide = Guide(ctx)
        while True:
            if ctrl.is_closed() and (guide.page is None or guide.page.is_closed()):
                break
            try:
                c = cmds.get(timeout=0.5)
            except queue.Empty:
                continue
            if c[0] == "tour":
                try:
                    guide.run(c[1])
                except Exception as e:  # de gids mag nooit vastlopen op één vraag
                    guide.set_status(n=None, k=0, N=0, text=f"Er ging iets mis: {e}. Kies opnieuw een vraag.",
                                     note="", ans=False, code=None, h=None)
        ctx.close()
    srv.shutdown()


if __name__ == "__main__":
    main()
