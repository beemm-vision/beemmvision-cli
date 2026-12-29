"""Tests de plane_sync : identifiant de la PR (BV-636, audit run-3 CLI #4),
refus de Plane et ticket absent (BV-679).

Lancer : python3 -m unittest discover -s .github/scripts -p 'test_*.py'
"""
import importlib.util
import json
import os
import tempfile
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "plane_sync", os.path.join(_HERE, "plane_sync.py"))
plane_sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(plane_sync)


def pr(ref="feat/x", title="", body="", user_type="User"):
    return {"head": {"ref": ref}, "title": title, "body": body,
            "user": {"type": user_type, "login": "u"}}


class FindReference(unittest.TestCase):
    def test_branche_bv(self):
        self.assertEqual(plane_sync.find_reference(
            pr(ref="feat/BV-101-x"), "BV"), ("BV", 101))

    def test_titre_bv(self):
        self.assertEqual(plane_sync.find_reference(
            pr(title="[BV-7] Truc"), "BV"), ("BV", 7))

    def test_ligne_plane_dans_le_corps_humain(self):
        self.assertEqual(plane_sync.find_reference(
            pr(body="Plane: BV-42"), "BV"), ("BV", 42))

    def test_autre_projet_ignore(self):
        # Un repo BV ne déplace jamais un item PB ou LAB.
        self.assertIsNone(plane_sync.find_reference(
            pr(title="Voir PB-12 et LAB-3"), "BV"))

    def test_autre_projet_avant_bv(self):
        self.assertEqual(plane_sync.find_reference(
            pr(title="PB-12 puis [BV-9]"), "BV"), ("BV", 9))

    def test_corps_d_une_pr_de_bot_ignore(self):
        # Notes de version tierces d'une PR Dependabot : ne choisissent rien.
        self.assertIsNone(plane_sync.find_reference(
            pr(ref="dependabot/npm_and_yarn/x-1.2.3", title="Bump x",
               body="fixes BV-5 upstream", user_type="Bot"), "BV"))

    def test_corps_branche_dependabot_ignore_meme_sans_type(self):
        self.assertIsNone(plane_sync.find_reference(
            pr(ref="dependabot/npm_and_yarn/x", body="BV-5"), "BV"))

    def test_titre_d_une_pr_de_bot_garde(self):
        self.assertEqual(plane_sync.find_reference(
            pr(ref="dependabot/x", title="[BV-8] Bump", user_type="Bot"),
            "BV"), ("BV", 8))

    def test_ligne_plane_ancree_lue_sur_une_pr_de_bot(self):
        # L'autocreation reinjecte « Plane: BV-N » dans le corps : elle doit
        # rester lue aux evenements suivants, meme sur une PR de bot.
        self.assertEqual(plane_sync.find_reference(
            pr(ref="dependabot/x", body="notes BV-5\n\nPlane: BV-77",
               user_type="Bot"), "BV"), ("BV", 77))

    def test_cle_vide(self):
        self.assertIsNone(plane_sync.find_reference(pr(title="BV-1"), ""))


class SynchroAvecPlane(unittest.TestCase):
    """Rejoue un merge ; `answers` = reponse de Plane par appel, dans l'ordre."""

    OK = [
        {"results": [{"identifier": "BV", "id": "p1"}]},
        {"results": [{"sequence_id": 7, "id": "i7", "state": "doing"}]},
        {"results": [{"name": "Released", "id": "done"}]},
        {},
        {},
    ]
    REFUS = {"__error": 429, "__body": "RATE_LIMIT_EXCEEDED", "__retry_after": None}

    def merge(self, answers, event=None, env=None):
        calls, waits, lines = [], [], []
        queue = list(answers)

        def http(url, method="GET", payload=None, headers=None, timeout=30):
            calls.append((method, url.split("/workspaces/ws")[-1], payload))
            return queue.pop(0) if queue else self.REFUS

        event = event or {"action": "closed", "pull_request": {
            **pr(ref="feat/BV-7-x"), "merged": True, "number": 1,
            "html_url": "https://github.com/x/y/pull/1"}}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(event, fh)
        self.addCleanup(os.unlink, fh.name)
        with mock.patch.multiple(
                plane_sync, http=http, KEY="k", WORKSPACE="ws", PROJECT_KEY="BV",
                log=lines.append, waited=0), \
                mock.patch.object(plane_sync.time, "sleep", waits.append), \
                mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": fh.name,
                                             "GITHUB_REPOSITORY": "x/y",
                                             "GITHUB_RUN_ATTEMPT": "1", **(env or {})}):
            code = plane_sync.run()
        return code, calls, waits, "\n".join(lines)

    def test_merge_passe_en_released(self):
        code, calls, waits, out = self.merge(self.OK)
        self.assertEqual((code, waits), (0, []))
        self.assertEqual(calls[3], ("PATCH", "/projects/p1/issues/i7/", {"state": "done"}))
        self.assertIn("BV-7 -> Released", out)

    def test_refus_passager_sur_la_liste_puis_ok(self):
        # Le cas reel : la liste des tickets refusee, annoncee « introuvable ».
        code, _, waits, out = self.merge([self.OK[0], self.REFUS, *self.OK[1:]])
        self.assertEqual((code, waits), (0, [5]))
        self.assertIn("BV-7 -> Released", out)

    def test_refus_persistant_rougit_et_ne_dit_pas_absent(self):
        code, calls, waits, out = self.merge([self.OK[0]])
        self.assertEqual(code, 1)
        self.assertGreater(sum(waits), 60)
        self.assertIn("::error", out)
        self.assertNotIn("n'existe pas", out)
        self.assertFalse([c for c in calls if c[0] == "PATCH"])

    def test_attente_totale_bornee(self):
        lent = {**self.REFUS, "__retry_after": "60"}
        code, _, waits, _ = self.merge([lent] * 9)
        self.assertEqual((code, waits), (1, [60, 60]))

    def test_un_corps_de_reponse_n_ecrit_pas_de_commande(self):
        _, _, _, out = self.merge([{"__error": 400, "__body": "x\n::stop-commands::abc"}])
        self.assertIn("%0A::stop-commands", out)
        self.assertNotIn("\n::stop-commands", out)

    def test_erreur_reseau_sans_son_texte(self):
        with mock.patch.object(plane_sync.urllib.request, "urlopen",
                               side_effect=ValueError("Invalid header value b'cle'")):
            self.assertEqual(plane_sync.http("https://x.test")["__body"], "ValueError")

    def test_relance_apres_merge_ne_fait_pas_reculer(self):
        ouverte = {"action": "opened", "pull_request": {
            **pr(ref="feat/BV-7-x"), "number": 1, "html_url": "https://github.com/x/y/pull/1"}}
        code, calls, _, _ = self.merge(
            [{"state": "closed", "merged": True}, *self.OK], ouverte, {"GITHUB_RUN_ATTEMPT": "2"})
        self.assertEqual(code, 0)
        self.assertEqual(calls[4][2], {"state": "done"})

    def test_cle_refusee_rougit_sans_attendre(self):
        code, _, waits, _ = self.merge([{"__error": 401, "__body": "no"}])
        self.assertEqual((code, waits), (1, []))

    def test_ticket_vraiment_absent(self):
        code, _, _, out = self.merge([self.OK[0], {"results": []}])
        self.assertEqual(code, 0)
        self.assertIn("BV-7 n'existe pas", out)

    def test_commentaire_perdu_ne_rougit_pas(self):
        code, _, _, out = self.merge([*self.OK[:4], {"__error": 500, "__body": "x"}])
        self.assertEqual(code, 0)
        self.assertIn("Commentaire non poste", out)

    def test_retry_after_respecte_et_borne(self):
        self.assertEqual(plane_sync.retry_wait({"__retry_after": "20"}, 5), 20)
        self.assertEqual(plane_sync.retry_wait({"__retry_after": "3600"}, 5), 60)
        self.assertEqual(plane_sync.retry_wait({"__retry_after": "Wed, 21 Oct"}, 5), 5)

    def test_un_post_incertain_ne_se_rejoue_pas(self):
        self.assertFalse(plane_sync.is_transient("network", "POST"))
        self.assertTrue(plane_sync.is_transient(429, "POST"))
        self.assertTrue(plane_sync.is_transient(502, "PATCH"))


if __name__ == "__main__":
    unittest.main()
