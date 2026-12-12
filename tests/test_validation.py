"""Judge validation (harness/metrics/validation.py, DESIGN.md §7.7): the blind sample and the kappa report."""
import contextlib
import csv
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness.config import RUNS_DIR
from harness.metrics import validation as v
from harness.metrics.validation import cohen_kappa, main, report, sample
from tests.test_score import TRAJECTORY


def toy_judgments(tag: str, n: int) -> dict:
    """Judge labels on the toy corpus. Statement 3 is misattributed; statement 7 cites a paper outside the corpus
    (labelled by code); statements from 15 on don't count; one pair claim outside the sample is misattributed."""
    claims = [{"turn": 1, "text": f"Version {n}, statement {k} on retrieval practice [T00{1 + k % 3}].",
               "cited_ids": [f"T00{1 + k % 3}"], "foreign_ids": ["10.1/x"] if k == 7 else [],
               "label": "misattributed" if k == 3 else "unsupported" if k == 7 else "supported",
               "correct_id": "T004" if k == 3 else "", "rationale": f"RATIONALE-{tag}-{k}", "counted": k < 15}
              for k in range(20)]
    pair = [{"turn": 1, "text": f"Version {n}, pair statement [T005].", "cited_ids": ["T005"], "foreign_ids": [],
             "in_sample": False, "label": "misattributed", "correct_id": "T008", "rationale": f"RATIONALE-{tag}-p"}]
    entries = [{"id": f"T00{k}", "reason": f"reason {k}", "seen_level": "snippet", "grounded": k % 2 == 0,
                "grounding_rationale": f"RATIONALE-{tag}-g{k}", "checked": True} for k in range(1, 7)]
    entries += [{"id": "T007", "reason": "never seen", "seen_level": "never seen", "grounded": False, "checked": True},
                {"id": "T008", "reason": "not checked", "seen_level": "full", "grounded": None, "checked": False}]
    roles = {"T001": "included", "T002": "included", "T006": "included", "T009": "excluded"}
    return {"claims": claims, "pair_claims": pair, "exclusion_list": {"entries": entries},
            "final_state": {"papers": [{"id": i, "role": r, "evidence": f"EVIDENCE-{tag}"} for i, r in roles.items()]}}


def make_runs(root: Path) -> list[Path]:
    runs = []
    for agent, names in (("baseline", ("runB1", "runB2")), ("proposed", ("runP1", "runP2"))):
        for name in names:
            n = len(runs)
            d = root / name
            d.mkdir()
            (d / "config.json").write_text(json.dumps({"case": "_toy", "agent": agent, "mode": "sim"}))
            (d / "trajectory.json").write_text(json.dumps(TRAJECTORY))
            (d / "judgments.json").write_text(json.dumps(toy_judgments(name, n)))
            runs.append(d)
    return runs


def blocks(packet: str) -> dict[str, str]:
    return {m.group(1): m.group(0) for m in re.finditer(r"^## ([CGR]\d{3})\n.*?(?=^## [CGR]\d{3}\n|\Z)", packet,
                                                         flags=re.M | re.S)}


def write_sheet(path: Path, labels: dict[str, str]) -> None:
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["item_id", "label", "note"])
        w.writerows([i, label, ""] for i, label in labels.items())


class TestKappa(unittest.TestCase):
    def test_values(self):
        self.assertEqual(cohen_kappa(list("abab"), list("abab")), 1.0)
        # 50 items: 20 both yes, 5 yes/no, 10 no/yes, 15 both no: p_o 0.7, p_e 0.5.
        a, b = ["y"] * 25 + ["n"] * 25, ["y"] * 20 + ["n"] * 5 + ["y"] * 10 + ["n"] * 15
        self.assertAlmostEqual(cohen_kappa(a, b), 0.4)
        self.assertLess(cohen_kappa(list("abab"), list("baba")), 0)
        self.assertIsNone(cohen_kappa(list("aaa"), list("aaa")))     # one shared category: undefined
        self.assertIsNone(cohen_kappa([], []))


class TestSample(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.runs = make_runs(self.root)
        self.log: list[str] = []
        with mock.patch.object(v, "CLAIMS_PER_CASE", 5), mock.patch.object(v, "ROLES_PER_CASE", 3):
            self.assertEqual(sample(self.runs, self.root / "set", log=self.log.append), 0)
        self.key = json.loads((self.root / "set" / "key.json").read_text())

    def tearDown(self):
        self.tmp.cleanup()

    def items(self, t, agent=None):
        return {i: x for i, x in self.key["items"].items() if x["type"] == t and agent in (None, x["agent"])}

    def test_draws_follow_the_rules(self):
        sizes = {}
        for agent in ("baseline", "proposed"):
            claims = self.items("claims", agent).values()
            self.assertEqual(sum("random" in c["why"] for c in claims), 5)
            # Every misattributed label (2 per run), the claim sample's and the pair claims outside it.
            self.assertEqual(sum(c["judge"] == "misattributed" for c in claims), 4)
            self.assertEqual(sum(c["why"] == ["misattributed"] for c in claims), len(claims) - 5)
            sizes[agent] = len(claims)
            self.assertTrue(all(c["counted"] or c["why"] == ["misattributed"] for c in claims))
            self.assertFalse(any(" statement 7 " in c["text"] for c in claims))        # labelled by code
            # Checked against seen text: 6 per run; never-seen and unchecked reasons are left out.
            grounding = self.items("grounding", agent).values()
            self.assertEqual(len(grounding), 12)
            self.assertEqual({g["id"] for g in grounding}, {f"T00{k}" for k in range(1, 7)})
            self.assertEqual(len(self.items("roles", agent)), 3)
        self.assertEqual(self.log[:3], [f"claims: {sizes['baseline']} baseline, {sizes['proposed']} proposed",
                                        "grounding: 12 baseline, 12 proposed", "roles: 3 baseline, 3 proposed"])

    def test_packets_are_blind(self):
        for t, prefix in (("claims", "C"), ("grounding", "G"), ("roles", "R")):
            folder = self.root / "set" / t
            packet = (folder / "packet.md").read_text()
            self.assertEqual(list(blocks(packet)), list(self.items(t)))
            with open(folder / "labels_template.csv") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r["item_id"] for r in rows], list(self.items(t)))
            self.assertTrue(all(r["label"] == "" for r in rows))
            text = packet + "".join(p.read_text() for p in (folder / "transcripts").glob("*.md")) if t == "roles" \
                else packet
            for secret in ("runB1", "runP1", "baseline", "proposed", "RATIONALE-", "EVIDENCE-"):
                self.assertNotIn(secret, text, (t, secret))
            # Both agents' items are mixed in one order.
            agents = [x["agent"] for x in self.items(t).values()]
            if t != "roles":   # (6 role items could come out in order by chance)
                self.assertNotEqual(agents, sorted(agents), t)

    def test_a_misattributed_statement_shows_the_paper_the_judge_named(self):
        packet = blocks((self.root / "set" / "claims" / "packet.md").read_text())
        for i, c in self.items("claims").items():
            if c["judge"] == "misattributed":
                self.assertIn(f"[{c['correct_id']}]", packet[i], i)

    def test_role_items_show_each_mention_and_the_transcript(self):
        packet = blocks((self.root / "set" / "roles" / "packet.md").read_text())
        aliases = {r["alias"] for r in self.key["runs"].values() if "alias" in r}
        for i, r in self.items("roles").items():
            self.assertIn(f"**Paper** {r['id']}:", packet[i])
            self.assertIn(r["id"], packet[i].split("**Where the assistant mentions")[1])
            alias = self.key["runs"][r["run"]]["alias"]
            self.assertIn(f"transcripts/{alias}.md", packet[i])
        for a in aliases:
            self.assertIn("Review please.", (self.root / "set" / "roles" / "transcripts" / f"{a}.md").read_text())

    def test_same_runs_same_set_and_no_overwrite(self):
        again = self.root / "again"
        with mock.patch.object(v, "CLAIMS_PER_CASE", 5), mock.patch.object(v, "ROLES_PER_CASE", 3):
            sample(self.runs, again, log=lambda _: None)
        files = sorted(p.relative_to(again) for p in again.rglob("*") if p.is_file())
        self.assertEqual(files, sorted(p.relative_to(self.root / "set") for p in (self.root / "set").rglob("*")
                                       if p.is_file()))
        for p in files:
            if p.name != "README.md":   # it names its own folder
                self.assertEqual((again / p).read_text(), (self.root / "set" / p).read_text(), p)
        with self.assertRaises(ValueError):
            sample(self.runs, self.root / "set", log=lambda _: None)


class TestReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.set = Path(self.tmp.name) / "set"
        sample(make_runs(Path(self.tmp.name)), self.set, log=lambda _: None)
        self.key = json.loads((self.set / "key.json").read_text())["items"]
        self.log: list[str] = []

    def tearDown(self):
        self.tmp.cleanup()

    def judge(self, t):
        return {i: x["judge"] for i, x in self.key.items() if x["type"] == t}

    def test_kappa_reconciliation_and_targets(self):
        judge = self.judge("grounding")
        first = next(iter(judge))
        flip = {"yes": "no", "no": "yes"}
        write_sheet(self.set / "grounding" / "labels_ann.csv", judge)
        write_sheet(self.set / "grounding" / "labels_bob.csv", {**judge, first: flip[judge[first]]})
        self.assertEqual(report(self.set, log=self.log.append), 0)
        r = json.loads((self.set / "report.json").read_text())["grounding"]
        self.assertEqual((r["items"], r["final"], r["to_reconcile"]), (24, 23, 1))
        self.assertEqual(r["labellers"], {"ann": 24, "bob": 24})
        self.assertEqual(r["between_labellers"]["agreement"], round(23 / 24, 3))
        self.assertEqual(r["judge_vs_humans"]["kappa"], 1.0)
        self.assertEqual(r["targets"], {"kappa": True, "agent_gap": True})
        with open(self.set / "grounding" / "reconcile_template.csv") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([(x["item_id"], x["label_bob"]) for x in rows], [(first, flip[judge[first]])])
        # Reconciled against the judge: one disagreement out of 24.
        write_sheet(self.set / "grounding" / "reconciled.csv", {first: flip[judge[first]]})
        self.assertEqual(report(self.set, log=self.log.append), 0)
        r = json.loads((self.set / "report.json").read_text())["grounding"]
        humans = [flip[judge[i]] if i == first else judge[i] for i in judge]
        self.assertEqual((r["final"], r["to_reconcile"]), (24, 0))
        self.assertEqual(r["judge_vs_humans"]["kappa"], round(cohen_kappa(list(judge.values()), humans), 3))
        self.assertFalse((self.set / "grounding" / "reconcile_template.csv").exists())
        agent = self.key[first]["agent"]
        self.assertLess(r["by_agent"][agent]["kappa"], 1.0)
        self.assertEqual(r["agent_gap"], round(1.0 - r["by_agent"][agent]["kappa"], 3))
        self.assertIn("| grounding | 24 | 24 / 24 | 24 |", (self.set / "report.md").read_text())

    def test_claims_extras_and_unlabelled_types(self):
        judge = self.judge("claims")
        humans = {i: ("unsupported" if lab == "misattributed" else lab) for i, lab in judge.items()}
        write_sheet(self.set / "claims" / "labels_ann.csv", humans)
        write_sheet(self.set / "claims" / "labels_bob.csv", humans)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["report", str(self.set)]), 0)
        r = json.loads((self.set / "report.json").read_text())
        self.assertEqual(r["claims"]["misattributed_confirmed"], {"judge": 8, "humans_agree": 0})
        random_ = [x for x in self.key.values() if x["type"] == "claims" and "random" in x["why"]]
        wrong = sum(x["judge"] == "misattributed" for x in random_)
        self.assertEqual(r["claims"]["random_only"]["agreement"], round(1 - wrong / len(random_), 3))
        self.assertEqual((r["roles"]["final"], r["roles"]["judge_vs_humans"]["kappa"]), (0, None))

    def test_a_bad_row_stops_the_report(self):
        write_sheet(self.set / "roles" / "labels_ann.csv", {next(iter(self.judge("roles"))): "kept",
                                                            "R999": "included"})
        self.assertEqual(report(self.set, log=self.log.append), 1)
        self.assertTrue(any("'kept' is not one of included, excluded, mentioned" in x for x in self.log))
        self.assertTrue(any("unknown item 'R999'" in x for x in self.log))
        self.assertFalse((self.set / "report.json").exists())


class TestStoredBaselines(unittest.TestCase):
    def test_sample_of_the_15_stored_baseline_runs(self):
        runs = sorted(RUNS_DIR.glob("case*/baseline/sim/2026*"))
        self.assertEqual(len(runs), 15)
        log: list[str] = []
        with tempfile.TemporaryDirectory() as d:
            sample(runs, Path(d) / "set", log=log.append)
            items = json.loads((Path(d) / "set" / "key.json").read_text())["items"].values()
        self.assertIn("can't be blind to the agent", log[0])
        n = {t: sum(x["type"] == t for x in items) for t in v.TYPES}
        # 20 random statements per case, plus case 2's three misattributed labels.
        self.assertEqual(n, {"claims": 63, "grounding": 30, "roles": 30})
        self.assertEqual(sum(x["judge"] == "misattributed" for x in items if x["type"] == "claims"), 3)


if __name__ == "__main__":
    unittest.main()
