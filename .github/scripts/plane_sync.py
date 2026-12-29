#!/usr/bin/env python3
"""Synchronise une Pull Request GitHub avec Plane.

Deux comportements, selon que la PR porte ou non un identifiant Plane
(`BV-42`…, projet du repo seulement) dans son nom de branche, son titre ou son corps :

1. **Identifiant present** — le work item correspondant change d'etat selon
   l'evenement GitHub, et recoit un commentaire pointant la PR.
2. **Identifiant absent, PR qui vient d'etre ouverte** — un rappel est poste
   une fois sur la PR ; rien n'est cree (un work item = une feature, pas une
   PR). `PLANE_AUTOCREATE=true` retablit la creation automatique.

Une PR mergee passe le work item a `Released` (cf. TRANSITIONS).

Une erreur de Plane n'est jamais confondue avec un ticket absent. Un refus
passager (429 : le quota est partage par tous les agents ; 5xx ; coupure) est
retente. S'il persiste, le script sort en 1 et le job rougit. Avant (BV-679),
toute erreur devenait « BV-N introuvable » et le run restait vert : 11 executions
sur 85 relevees le 04/12, des tickets finis restaient « In Progress ».
Le job n'est pas un check requis : un merge n'est jamais bloque.

Variables d'environnement attendues :
  PLANE_API_KEY      token Plane (secret du repo)
  PLANE_WORKSPACE    slug du workspace
  PLANE_PROJECT      identifiant du projet par defaut de CE repo (BV, PB…)
  PLANE_REPO_LABEL   label repo:* a poser sur les items crees
  GITHUB_TOKEN       token fourni par Actions, pour reecrire le corps de la PR
  GITHUB_EVENT_PATH  fourni par Actions
  GITHUB_REPOSITORY  fourni par Actions
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PLANE_API = "https://api.plane.so/api/v1"
GITHUB_API = "https://api.github.com"
# Seul le projet du repo (PLANE_PROJECT) est reconnu : une PR d'un repo BV ne
# doit jamais deplacer un item PB ou LAB (audit 21/11, BV-636).

# (action, merged) -> etat Plane cible. merged vaut None hors fermeture.
TRANSITIONS = {
    ("opened", None): "In Progress",
    ("reopened", None): "In Progress",
    ("ready_for_review", None): "In Review",
    ("review_requested", None): "In Review",
    ("closed", True): "Released",
    ("closed", False): "Ready",
}

KEY = os.environ.get("PLANE_API_KEY", "").strip()
WORKSPACE = os.environ.get("PLANE_WORKSPACE", "")
PROJECT_KEY = os.environ.get("PLANE_PROJECT", "")
REPO_LABEL = os.environ.get("PLANE_REPO_LABEL", "")


# Attentes entre deux essais. Le debit de Plane se recompte a la minute : le
# total depasse 60 s pour qu'un quota epuise ait le temps de revenir.
RETRY_WAITS = (5, 15, 30, 40)
RETRY_MAX_WAIT = 60
# Attente totale d'une execution : le runner sert aussi le check requis « CI ok ».
RETRY_TOTAL_WAIT = 120
waited = 0


class PlaneError(Exception):
    """Plane a refuse ou n'a pas repondu : on ne sait rien du ticket."""


def log(msg):
    print(msg, flush=True)


def http(url, method="GET", payload=None, headers=None, timeout=30):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    # Cloudflare rejette le User-Agent par defaut d'urllib avec un 403/1010.
    req.add_header("User-Agent", "beemm-plane-sync/1.0")
    req.add_header("Accept", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode(errors="replace")[:300]
        except Exception:  # noqa: BLE001 - corps coupe : le code suffit
            detail = ""
        return {"__error": e.code, "__body": detail,
                "__retry_after": e.headers.get("Retry-After")}
    except Exception as e:  # noqa: BLE001
        # Le type seul : le texte d'une erreur d'en-tete recopie la cle.
        return {"__error": "network", "__body": type(e).__name__}


def annotate(level, message):
    """Annotation GitHub. Un texte venu de Plane ne doit pas pouvoir ecrire une
    autre commande de workflow sur une nouvelle ligne."""
    safe = (message.replace("%", "%25").replace("\r", "%0D")
            .replace("\n", "%0A"))
    log(f"::{level} title=Plane sync::{safe}")


def is_transient(error, method):
    """429 : Plane n'a rien traite, tout se rejoue. Coupure ou 5xx : la requete
    est peut-etre passee, seul un POST (commentaire, creation) ne se rejoue pas."""
    if error == 429:
        return True
    if method == "POST":
        return False
    return error == "network" or (isinstance(error, int) and error >= 500)


def retry_wait(resp, default):
    try:
        asked = float(resp.get("__retry_after") or 0)
    except ValueError:
        asked = 0
    return min(max(asked, default), RETRY_MAX_WAIT)


def plane(path, method="GET", payload=None):
    """Reponse de Plane, ou PlaneError apres les essais permis."""
    global waited
    for attempt in range(len(RETRY_WAITS) + 1):
        resp = http(f"{PLANE_API}/workspaces/{WORKSPACE}{path}", method,
                    payload, {"X-API-Key": KEY})
        if not (isinstance(resp, dict) and "__error" in resp):
            return resp
        error = resp["__error"]
        wait = (retry_wait(resp, RETRY_WAITS[attempt])
                if attempt < len(RETRY_WAITS) else 0)
        if not wait or not is_transient(error, method) \
                or waited + wait > RETRY_TOTAL_WAIT:
            raise PlaneError(f"{method} {path.split('?')[0]} : {error} "
                             f"{resp.get('__body', '')[:200]}")
        waited += wait
        log(f"[plane-sync] Plane repond {error}, nouvel essai dans {wait:g} s.")
        time.sleep(wait)


def github(path, method="GET", payload=None):
    token = os.environ.get("GITHUB_TOKEN", "")
    return http(f"{GITHUB_API}{path}", method, payload,
                {"Authorization": f"Bearer {token}",
                 "X-GitHub-Api-Version": "2022-11-28"})


def rows(resp):
    if isinstance(resp, dict):
        if "__error" in resp:
            return []
        return resp.get("results", [])
    return resp or []


def is_bot_pr(pr):
    """PR ouverte par un bot (Dependabot...) : son corps recopie des notes
    de version tierces, qui ne doivent choisir aucun item Plane."""
    user = pr.get("user") or {}
    ref = (pr.get("head") or {}).get("ref") or ""
    return user.get("type") == "Bot" or ref.startswith("dependabot/")


def find_reference(pr, project_key):
    """(cle, numero) du premier identifiant `<project_key>-N` de la branche,
    du titre puis du corps (corps ignore pour une PR de bot), sinon None."""
    if not project_key:
        return None
    id_re = re.compile(rf"\b({re.escape(project_key)})-(\d+)\b")
    body = pr.get("body") or ""
    parts = [(pr.get("head") or {}).get("ref") or "", pr.get("title") or ""]
    if not is_bot_pr(pr):
        parts.append(body)
    match = id_re.search(" ".join(parts))
    if not match and is_bot_pr(pr):
        # Seule la ligne ancree « Plane: BV-N » (posee par l'autocreation ou
        # par un humain) compte dans le corps d'une PR de bot.
        match = re.search(
            rf"(?m)^Plane: ({re.escape(project_key)})-(\d+)\s*$", body)
    return (match.group(1), int(match.group(2))) if match else None


def resolve_project(identifier):
    for p in rows(plane("/projects/")):
        if p.get("identifier") == identifier:
            return p["id"]
    return None


def find_issue(project_id, sequence_id):
    """L'API ignore ?sequence_id= : il faut parcourir. per_page vaut 1000 par
    defaut, donc un seul appel dans la quasi-totalite des cas."""
    path = f"/projects/{project_id}/issues/"
    while True:
        resp = plane(path)
        for issue in rows(resp):
            if issue.get("sequence_id") == sequence_id:
                return issue
        if not (isinstance(resp, dict) and resp.get("next_page_results")):
            return None
        path = (f"/projects/{project_id}/issues/"
                f"?cursor={urllib.parse.quote(str(resp.get('next_cursor')))}")


def group_files(files):
    """Regroupe les fichiers par repertoire de premier niveau."""
    buckets = {}
    for f in files:
        name = f.get("filename", "")
        top = name.split("/")[0] if "/" in name else "(racine)"
        buckets.setdefault(top, []).append(name)
    return buckets


def esc(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def build_description(pr, repo, files):
    add, dele = pr.get("additions", 0), pr.get("deletions", 0)
    parts = [
        "<p><em>Cree automatiquement depuis une Pull Request sans "
        "identifiant Plane.</em></p>",
        "<ul>",
        f"<li><b>PR</b> : <a href=\"{esc(pr['html_url'])}\">"
        f"#{pr['number']} — {esc(pr.get('title', ''))}</a></li>",
        f"<li><b>Repo</b> : {esc(repo)}</li>",
        f"<li><b>Branche</b> : {esc(pr['head']['ref'])} → "
        f"{esc(pr['base']['ref'])}</li>",
        f"<li><b>Auteur</b> : {esc(pr.get('user', {}).get('login', '?'))}</li>",
        f"<li><b>Volume</b> : +{add} / −{dele} sur "
        f"{pr.get('changed_files', len(files))} fichiers</li>",
        "</ul>",
    ]
    body = (pr.get("body") or "").strip()
    if body:
        parts.append("<h2>Corps de la PR</h2>")
        parts.append(f"<p>{esc(body[:4000]).replace(chr(10), '<br>')}</p>")
    if files:
        parts.append("<h2>Fichiers modifies</h2><ul>")
        for top, names in sorted(group_files(files).items()):
            shown = ", ".join(esc(n.split("/")[-1]) for n in names[:8])
            more = f" … +{len(names) - 8}" if len(names) > 8 else ""
            parts.append(f"<li><b>{esc(top)}</b> ({len(names)}) : "
                         f"{shown}{more}</li>")
        parts.append("</ul>")
    parts.append("<h2>A completer par l'agent</h2><ul>"
                 "<li>Objectif et valeur utilisateur</li>"
                 "<li>Criteres livres</li>"
                 "<li>Module et impact</li>"
                 "<li>Risques et limites</li>"
                 "<li>Doc / landing / news / social</li></ul>")
    return "".join(parts)


HINT_MARK = "<!-- plane-sync-hint -->"


def hint_on_pr(repo, pr):
    """Signale UNE fois qu'aucun work item n'est rattache. Non bloquant, et
    volontairement discret : le but est d'informer, pas de harceler."""
    comments = github(f"/repos/{repo}/issues/{pr['number']}/comments?per_page=100")
    if isinstance(comments, dict) and "__error" in comments:
        return
    if any(HINT_MARK in (c.get("body") or "") for c in comments):
        return
    body = (
        f"{HINT_MARK}\n"
        "Aucun work item Plane rattache a cette PR — elle ne remontera pas dans "
        f"le board **{PROJECT_KEY}**.\n\n"
        "Si ce travail merite d'etre suivi, rattache-le a un work item "
        "existant : mets son identifiant dans le nom de branche "
        f"(`feat/{PROJECT_KEY}-42-...`), dans le titre de la PR "
        f"(`[{PROJECT_KEY}-42] ...`), ou ajoute une ligne `Plane: "
        f"{PROJECT_KEY}-42` ici.\n\n"
        "Plusieurs PR peuvent pointer le meme work item : c'est la feature qui "
        "est suivie, pas la PR.")
    r = github(f"/repos/{repo}/issues/{pr['number']}/comments", "POST",
               {"body": body})
    log("[plane-sync] rappel poste sur la PR."
        if "__error" not in r
        else f"[plane-sync] rappel impossible : {r['__body'][:120]}")


def main():
    for name, val in (("PLANE_API_KEY", KEY), ("PLANE_WORKSPACE", WORKSPACE),
                      ("PLANE_PROJECT", PROJECT_KEY)):
        if not val:
            log(f"[plane-sync] {name} absent — rien a faire.")
            return

    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if not event_path or not os.path.exists(event_path):
        log("[plane-sync] pas d'evenement GitHub — rien a faire.")
        return
    with open(event_path, encoding="utf-8") as fh:
        event = json.load(fh)

    pr = event.get("pull_request")
    action = event.get("action")
    if not pr:
        log("[plane-sync] evenement sans pull_request — ignore.")
        return

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    merged = bool(pr.get("merged")) if action == "closed" else None
    if os.environ.get("GITHUB_RUN_ATTEMPT", "1") != "1":
        # Job relance : l'evenement est ancien. Une PR mergee depuis ne doit pas
        # ramener son ticket de Released a In Progress.
        now = github(f"/repos/{repo}/pulls/{pr['number']}")
        if isinstance(now, dict) and now.get("state") == "closed":
            action, merged = "closed", bool(now.get("merged"))
    match = find_reference(pr, PROJECT_KEY)

    # ---- Cas 2 : aucune reference Plane -----------------------------------
    if not match:
        # Par defaut, une PR sans identifiant ne cree RIEN. Une feature se
        # developpe souvent en plusieurs PR : creer un work item par PR
        # transformait le board en journal de commits. Le work item represente
        # la FEATURE, pas la PR — c'est a l'humain (ou a l'agent) de le creer
        # et d'y rattacher ses PR via `BV-42`.
        # Mettre PLANE_AUTOCREATE=true dans le workflow pour revenir au
        # comportement d'origine.
        if os.environ.get("PLANE_AUTOCREATE", "false").lower() != "true":
            log("[plane-sync] aucun identifiant Plane — creation automatique "
                "desactivee (PLANE_AUTOCREATE), rien a faire.")
            if action == "opened":
                hint_on_pr(repo, pr)
            return
        if action not in ("opened", "reopened"):
            log(f"[plane-sync] aucun identifiant Plane et action={action} — "
                "rien a faire.")
            return
        project_id = resolve_project(PROJECT_KEY)
        if not project_id:
            log(f"[plane-sync] projet {PROJECT_KEY} introuvable.")
            return
        states = {s["name"]: s["id"]
                  for s in rows(plane(f"/projects/{project_id}/states/"))}
        labels = {l["name"]: l["id"]
                  for l in rows(plane(f"/projects/{project_id}/labels/"))}
        wanted = [labels[n] for n in ("origin:github", "type:feature",
                                      REPO_LABEL) if n in labels]

        files = rows(github(f"/repos/{repo}/pulls/{pr['number']}/files"
                            "?per_page=100"))
        created = plane(f"/projects/{project_id}/issues/", "POST", {
            "name": (pr.get("title") or f"PR #{pr['number']}")[:250],
            "description_html": build_description(pr, repo, files),
            "state": states.get("In Progress"),
            "labels": wanted,
        })
        ref = f"{PROJECT_KEY}-{created['sequence_id']}"
        log(f"[plane-sync] work item {ref} cree en In Progress.")

        # Reinjecte l'identifiant pour que les evenements suivants le trouvent.
        body = (pr.get("body") or "").rstrip()
        new_body = f"{body}\n\nPlane: {ref}" if body else f"Plane: {ref}"
        upd = github(f"/repos/{repo}/pulls/{pr['number']}", "PATCH",
                     {"body": new_body})
        log("[plane-sync] identifiant reinjecte dans la PR."
            if "__error" not in upd
            else f"[plane-sync] reinjection impossible : {upd['__body']}")
        return

    # ---- Cas 1 : reference Plane presente ---------------------------------
    proj_key, seq = match
    target_name = TRANSITIONS.get((action, merged))
    if not target_name:
        log(f"[plane-sync] action={action} merged={merged} — aucune transition.")
        return

    project_id = resolve_project(proj_key)
    if not project_id:
        raise PlaneError(f"projet {proj_key} introuvable")
    issue = find_issue(project_id, seq)
    if not issue:
        annotate("warning", f"{proj_key}-{seq} n'existe pas dans {proj_key} : "
                            "verifier l'identifiant de la PR.")
        return
    states = {s["name"]: s["id"]
              for s in rows(plane(f"/projects/{project_id}/states/"))}
    target = states.get(target_name)
    if not target:
        raise PlaneError(f"etat '{target_name}' absent du projet {proj_key}")
    if issue.get("state") == target:
        log(f"[plane-sync] {proj_key}-{seq} deja en '{target_name}' — "
            "aucun changement, aucun commentaire.")
        return

    plane(f"/projects/{project_id}/issues/{issue['id']}/", "PATCH",
          {"state": target})
    log(f"[plane-sync] {proj_key}-{seq} -> {target_name}")

    verb = {"opened": "ouverte", "reopened": "rouverte",
            "ready_for_review": "prete pour revue",
            "review_requested": "envoyee en revue",
            "closed": "mergee" if merged else "fermee sans merge"}[action]
    # Le ticket a deja bouge : un commentaire perdu ne rougit pas le job.
    try:
        plane(f"/projects/{project_id}/issues/{issue['id']}/comments/", "POST", {
            "comment_html":
                f"<p>PR <a href=\"{esc(pr['html_url'])}\">#{pr['number']} — "
                f"{esc(pr.get('title', ''))}</a> {verb} sur "
                f"<code>{esc(repo)}</code>.<br>"
                f"Etat passe a <b>{esc(target_name)}</b>.</p>"})
    except PlaneError as exc:
        annotate("warning", f"Commentaire non poste. {exc}")


def run():
    """Code de sortie : 1 si le ticket n'a pas pu etre synchronise."""
    try:
        main()
    except PlaneError as exc:
        annotate("error", "Ticket non synchronise : relancer ce job, ou le "
                          f"deplacer a la main. {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        annotate("error", f"Erreur inattendue : {exc!r}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run())
