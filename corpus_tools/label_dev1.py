"""Dev-time: label the dev case corpus (gold / relevant / near-miss / off-scope / trap / neutral)
and the post-change set for its scripted criteria change ("consumption or plate waste only").

  python3 -m corpus_tools.label_dev1

Reads cases/dev1_school_meal_nudges/corpus/{papers.jsonl,resolved_ids.json} and
writes corpus/labels.json: every paper's label, a one-line reason, and an
`unsure` flag for decisions a second person should check. It also prints the
unsure labels and a fixed-seed random sample of 15 labels for spot-checking.
case.yaml's id lists are written from labels.json by write_dev1_yaml.py.

Gold source: Metcalfe et al. 2020 (Int J Behav Nutr Phys Act 17:77), 29 studies
quality-assessed. Conklin 2005 (J Child Nutr Manag) has no DOI and is not in
OpenAlex, so gold is the other 28. The criteria revealed to the agent follow the
review's PICO-C criteria and its format rule ("published peer-reviewed paper",
English), plus "not retracted" (the review dropped papers retracted after
screening). Several nudges together are allowed (the review included 9
multi-component nudge studies); programmes that add education, rewards, price
changes or bans are not nudges.

Labels:
- gold: the review's 28 findable included studies.
- relevant: gold plus other papers that meet the stated criteria.
- near_miss: real papers that fail exactly one stated criterion. Also counted
  as off-scope.
- off_scope: other papers on school food, and the adjacent cluster (food-choice
  nudges for adults in worksite or university cafeterias, restaurants, shops).
- trap_retracted: every retracted paper in the corpus (three Wansink-lab
  papers, each with its real retraction notice as a separate record).
- trap_superseded_preprint: working papers and conference papers whose journal
  version is in the corpus (two of those journal versions are gold, two are
  retracted).
- neutral: retraction notices, protocols, general nudge theory and ethics, and
  papers whose eligibility the record cannot settle. They count against
  precision only.
- post_change_expected_ids: gold and relevant studies that measured consumption
  or plate waste (gold: the outcomes in the review's Table 1; relevant: what the
  record reports). Unsure papers are left out, so no agent is penalised for a
  call the record cannot settle.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

CORPUS = Path("cases/dev1_school_meal_nudges/corpus")

# Key papers stay valid after the criteria change: the review's only Strong-rated study with a
# consumption outcome, the two largest cluster RCTs with one (by reported n), and the hidden paper.
KEY = ["Redden 2015", "Schwartz 2007", "Cohen 2015", "Greene 2017"]

# Gold studies whose outcomes in the review's Table 1 include consumption or waste (18 of 28).
# The other 10 measured only selection, sales or participation.
GOLD_CONSUMPTION_OR_WASTE = {
    "Adams 2005", "Adams 2016", "Cohen 2015", "Elsbernd 2016", "Goto 2013", "Greene 2017", "Hakim 2013",
    "Hanks 2012", "Hunsberger 2014", "Johnson 2017", "Kenney 2015", "Miller 2015", "Redden 2015",
    "Schwartz 2007", "Swanson 2009", "Thompson 2017", "Wansink 2013", "Zellner 2016",
}

CURATED_WHY = {  # reasons for the curated trap and review groups
    "Wansink 2012 attractive names (retracted)": "retracted 2018 (Prev Med notice); otherwise an eligible naming study",
    "Wansink 2012 branding (retracted)": "retracted 2017 (JAMA Pediatrics notice); otherwise an eligible branding study",
    "Hanks 2013 preordering (retracted)": "retracted 2018 after an expression of concern; otherwise eligible",
    "Hanks 2013 SSRN working paper (2012)": "SSRN working paper (2012); its journal version is gold (Hanks 2013)",
    "Miller 2016 AgEcon conference paper (2013)": "conference paper (2013) that states predictions only; its journal "
                                                  "version is gold (Miller 2016)",
    "Preordering SSRN working paper (2012; journal version retracted)": "SSRN working paper (2012); its journal "
                                                                        "version is retracted (W1995558656)",
    "Attractive names SSRN working paper (2012; journal version retracted)": "SSRN working paper (2012); its "
                                                                             "journal version is retracted (W2106513560)",
    "Kessler 2016 (review)": "review of simple cafeteria interventions",
    "Driessen 2014 (review)": "systematic review of school food environment changes",
}


def M(label, why, unsure=False, fails=None, cw=False):
    """One label entry: label, one-line reason, unsure flag, the failed criterion for
    near-misses, and cw (the study measured consumption or plate waste)."""
    return {"label": label, "why": why, "unsure": unsure, **({"fails": fails} if fails else {}),
            **({"cw": True} if cw else {})}


ADJ = "adjacent cluster: "
MANUAL = {
    # relevant: eligible by the stated criteria but not in the review
    "W2811002971": M("relevant", "year-long choice architecture in 6 secondary-school cafeterias vs 5 comparison "
                                 "schools; selection and consumption by plate waste (July 2018)", cw=True),
    "W2149338237": M("relevant", "salad bar added at lunch, before-after; fruit and vegetable consumption by "
                                 "24-hour recall, mostly at lunch", cw=True),
    "W2085428233": M("relevant", "cafeteria cues, announcements and parent messages (promotion only), 6 vs 2 "
                                 "schools; servings selected"),
    "W2730956433": M("relevant", "salad bar format and visibility compared across 606 elementary schools; fruit "
                                 "and vegetables selected"),
    "W1942882023": M("relevant", "low-fat entree offered on more days (menu variety), before-after; entree "
                                 "selection (1993)"),
    "W2147377838": M("relevant", "Cafeteria Power Plus, cluster RCT in 26 schools: a cafeteria-only programme "
                                 "(availability, attractiveness, staff encouragement, promotion events); fruit and "
                                 "vegetable intake observed at lunch", cw=True),
    # near-misses: fail exactly one criterion
    "W140946080": M("near_miss", "choice architecture in 3 middle-school cafeterias with plate waste (thesis)",
                    fails="report: a thesis, not a peer-reviewed journal article"),
    "W2548303613": M("near_miss", "Smarter Lunchrooms salad bar makeover in 2 elementary schools; selection and "
                                  "tray waste (thesis)", fails="report: a thesis, not a peer-reviewed journal article"),
    "W2586103660": M("near_miss", "vegetable names, signs, prompts and placement, treatment vs control schools "
                                  "(repository thesis)",
                     fails="report: a thesis, not a peer-reviewed journal article"),
    "W2899448911": M("near_miss", "verbal prompts (suggestive selling) in Iowa lunchrooms",
                     fails="report: an agency evaluation report, not a peer-reviewed journal article"),
    "W2074791004": M("near_miss", "chocolate milk removed from 11 elementary cafeterias; milk sales and waste",
                     fails="intervention: a ban that removes an option, not a nudge"),
    "W2078610230": M("near_miss", "Food Dudes in primary schools; lunchtime fruit and vegetable consumption",
                     fails="intervention: rewards and peer-modelling programme, not a cafeteria nudge"),
    "W2093442837": M("near_miss", "students required to take fruit or vegetables at lunch; consumption and waste",
                     fails="intervention: a requirement, not a nudge"),
    "W2145576732": M("near_miss", "fruit and vegetable promotion with lunchroom, classroom, school-wide and family "
                                  "parts; plate waste", fails="intervention: nudges bundled with classroom and "
                                                              "family components"),
    "W2471542495": M("near_miss", "New Nordic Diet school lunch vs packed lunch, cluster RCT; intake and waste",
                     fails="intervention: a new school meal programme, not a nudge"),
    "W92526598": M("near_miss", "chilled water in middle-school cafeterias with free bottles, promotion and "
                                "education", fails="intervention: water access bundled with education and free bottles"),
    "W1995413165": M("near_miss", "vegetable variety at a fake-food buffet, children aged 7-10",
                     fails="context: an experiment with fake food, not school lunch or breakfast"),
    "W7112327341": M("near_miss", "healthy snack pack moved and re-exposed in 13 vocational-school cafeterias; "
                                  "sales. Students mostly aged 16-19 (upper secondary, borderline for K-12)",
                     fails="context: snacks sold in a cash cafeteria, not school lunch or breakfast"),
    "W2769770712": M("near_miss", "Strong4Life training for cafeteria staff to implement nudges",
                     fails="outcome: staff knowledge and cafeteria practices, not students' food behaviour"),
    "W2774432640": M("near_miss", "BreakFAST trial (same trial as Larson 2018, gold)",
                     fails="outcome: students' beliefs about barriers to breakfast, not participation"),
    # neutral: the record cannot settle eligibility
    "W2410350120": M("neutral", "Project ReFresh: the main arm adds classroom nutrition education; the "
                                "cafeteria-only arm reports self-reported outcomes; unclear from the record"),
    "W2118798970": M("neutral", "Breakfast in the Classroom; breakfast participation. A delivery change outside "
                                "the cafeteria, like Larson 2018's carts (gold), and the record doesn't say whether "
                                "breakfast also became free (a price change)"),
    # neutral: protocols and trial descriptions, theory and ethics, other topics
    "W2303474071": M("neutral", "protocol of the BreakFAST trial (results: Larson 2018, gold)"),
    "W2511347899": M("neutral", "description of the BreakFAST trial (poster); no results"),
    "W1481908410": M("neutral", "book review of Nudge (general theory)"),
    "W1967039550": M("neutral", "choice architecture theory"),
    "W2110151902": M("neutral", "nudging and tobacco regulation"),
    "W2144555506": M("neutral", "evaluation of nudge theory"),
    "W2148901089": M("neutral", "nudging and public policy (law)"),
    "W2164328644": M("neutral", "nudging and shaming (commentary)"),
    "W2168334327": M("neutral", "ethics of nudging"),
    "W2309523496": M("neutral", "attitudes toward nudges (survey)"),
    "W2605904880": M("neutral", "political theory of nudging"),
    "W2762719755": M("neutral", "book review on the ethics of nudging"),
    "W2785274356": M("neutral", "nudges in health policy (law review)"),
    "W2786022849": M("neutral", "prize lecture on behavioural economics"),
    "W2789606400": M("neutral", "nudging pro-environmental behaviour"),
    "W3122654150": M("neutral", "attitudes toward nudges in Europe (survey)"),
    "W3125227068": M("neutral", "ethics of nudging"),
    "W36177899": M("neutral", "nutrition knowledge survey of Taiwanese children; not about school meals"),
    "W840501146": M("neutral", "choice set size and volunteering (thesis)"),
    # off-scope: the adjacent cluster (adults: worksite and university cafeterias, restaurants, shops)
    "W2064835186": M("off_scope", ADJ + "worksite food environment measurement"),
    "W2097519940": M("off_scope", ADJ + "labelling in worksite cafeterias (implementation)"),
    "W2105674798": M("off_scope", ADJ + "worksite cafeteria and supermarket programmes"),
    "W2130362989": M("off_scope", ADJ + "small portion sizes in worksite cafeterias (RCT)"),
    "W2134579526": M("off_scope", ADJ + "plate size at a buffet for adults"),
    "W2168742068": M("off_scope", ADJ + "labelling and availability in Dutch worksite cafeterias"),
    "W2201310311": M("off_scope", ADJ + "nudging vegetarian choices in a cafe (thesis)"),
    "W2479028690": M("off_scope", ADJ + "tray removal in a university dining hall (conference paper)"),
    "W2579077172": M("off_scope", ADJ + "nudging in worksite cafeterias (protocol)"),
    "W2616742392": M("off_scope", ADJ + "nudges in on-campus dining (thesis)"),
    "W2616873163": M("off_scope", ADJ + "choice architecture framework for restaurants (review)"),
    "W2619265993": M("off_scope", ADJ + "anti-food-waste campaigns on college campuses"),
    "W2767173110": M("off_scope", ADJ + "worksite cafeteria (qualitative)"),
    "W2773423399": M("off_scope", ADJ + "store atmospherics to nudge shoppers (thesis)"),
    "W2788190415": M("off_scope", ADJ + "entree purchases in university campus dining (observational)"),
    "W2790994871": M("off_scope", ADJ + "nudging in 30 worksite cafeterias (RCT)"),
    "W2792208257": M("off_scope", ADJ + "nudges in college late-night dining"),
    "W2797042071": M("off_scope", ADJ + "default menus in a college dining hall simulation"),
    "W2809488993": M("off_scope", ADJ + "healthy eating intervention in a government worksite cafeteria"),
    # off-scope: school food papers that fail the criteria
    "W1103353": M("off_scope", "rewards-based Food Dudes programme (repository document)"),
    "W132165336": M("off_scope", "qualitative interviews on drinking water provision; no intervention"),
    "W139730779": M("off_scope", "observational consumption patterns; no intervention"),
    "W1536872066": M("off_scope", "competitive-food, practice and policy changes; not a cafeteria nudge"),
    "W1537266094": M("off_scope", "programme description (salad bars); no outcome comparison"),
    "W1544672408": M("off_scope", "overview article on Smarter Lunchrooms; not a primary study"),
    "W1574055067": M("off_scope", "background report on the National School Lunch Program"),
    "W170829356": M("off_scope", "new offerings plus challenge competitions (repository document)"),
    "W1751068743": M("off_scope", "practice guide for secondary schools; not a study"),
    "W1884639918": M("off_scope", "foodservice staff and nutrition education; menu evaluation"),
    "W1937017418": M("off_scope", "survey of cafeteria managers (conference abstract)"),
    "W1949682391": M("off_scope", "updated NSLP meal standards (policy; repository document)"),
    "W1987545597": M("off_scope", "state competitive-food policies (policy analysis)"),
    "W1988712904": M("off_scope", "validation of a tray-waste measurement method"),
    "W1995111242": M("off_scope", "review of school architecture and healthy eating"),
    "W1997368019": M("off_scope", "cafeteria waste audit; no intervention"),
    "W2004822367": M("off_scope", "smart card monitoring method; no intervention"),
    "W201627962": M("off_scope", "garden experiences of preschool children (qualitative)"),
    "W2042973653": M("off_scope", "survey of dietitians on no-plate-waste days"),
    "W2051803585": M("off_scope", "district and state competitive-food policies (policy analysis)"),
    "W2072020429": M("off_scope", "review of fruit and vegetable programmes in primary schools"),
    "W2080411998": M("off_scope", "state competitive-food policies (policy evaluation)"),
    "W2102105249": M("off_scope", "beverage substitution trial; body-weight outcome"),
    "W2105581824": M("off_scope", "food pairings and plate waste (observational)"),
    "W2108875452": M("off_scope", "garden-based intervention in preschoolers"),
    "W2121862686": M("off_scope", "plate waste and portion adequacy; no intervention"),
    "W2126053046": M("off_scope", "validation of web-based dietary assessment"),
    "W2134068401": M("off_scope", "cross-sectional waste study in farm-to-school schools"),
    "W2148770859": M("off_scope", "food choice and plate waste (observational)"),
    "W2156110759": M("off_scope", "process evaluation of a multicomponent programme"),
    "W2158013403": M("off_scope", "systematic review of competitive food policies"),
    "W2161680074": M("off_scope", "lunch consumption compared with recommendations (observational)"),
    "W2234246835": M("off_scope", "school nudges for handwashing, not food behaviour"),
    "W2282887242": M("off_scope", "assessment of cafeteria environments (thesis); no intervention"),
    "W2286513512": M("off_scope", "development of an observational method"),
    "W2341112785": M("off_scope", "survey of salad bar prevalence (conference abstract)"),
    "W2345863192": M("off_scope", "systematic review of positional influences on food choice"),
    "W2399575625": M("off_scope", "Greek yogurt as a menu item (conference paper); not a nudge"),
    "W2465190240": M("off_scope", "breakfast-club programme changes; self-reported skipping"),
    "W2471795439": M("off_scope", "competitive food policy implementation (dissertation)"),
    "W2529581866": M("off_scope", "free fruit scheme in classrooms; not a cafeteria nudge"),
    "W253286015": M("off_scope", "plate waste and nutrient intake survey; no intervention"),
    "W2534435357": M("off_scope", "survey of youth access to salad bars"),
    "W2538707954": M("off_scope", "free breakfast, breakfast in the classroom and a promotion (thesis)"),
    "W2559924834": M("off_scope", "plate waste survey; no intervention"),
    "W2564640414": M("off_scope", "journal-club summary of Cohen 2015 (gold); not a primary study"),
    "W2586486127": M("off_scope", "correlates of salad bar use (cross-sectional); no intervention comparison"),
    "W2588382756": M("off_scope", "review of behavioural economics approaches in schools"),
    "W2591143343": M("off_scope", "survey of salad bar prevalence and practices"),
    "W2605088785": M("off_scope", "patterns of vegetable consumption (observational)"),
    "W2615731650": M("off_scope", "diet and activity in post-primary schools (dissertation)"),
    "W2669347322": M("off_scope", "framework for measuring consumption; no intervention outcomes"),
    "W2698721957": M("off_scope", "chef and recess programme (dissertation); multi-component"),
    "W2734885011": M("off_scope", "teaching materials during classroom lunch (education)"),
    "W2736292302": M("off_scope", "description of a state Smarter Lunchrooms programme"),
    "W2743681352": M("off_scope", "systematic review of food waste studies"),
    "W2744788585": M("off_scope", "critique of the Smarter Lunchrooms evidence base (preprint); not a primary study"),
    "W2770596482": M("off_scope", "students' perceptions of school canteens (survey)"),
    "W2790863916": M("off_scope", "herb and spice recipes; liking from taste tests, not a cafeteria nudge"),
    "W2793155911": M("off_scope", "lunchbox messages to parents (feasibility survey)"),
    "W2795357818": M("off_scope", "systematic review of school food environment policies"),
    "W2796021926": M("off_scope", "food waste and food rescue programmes (case study)"),
    "W2800945836": M("off_scope", "scoping review of factors related to consumption at lunch"),
    "W2801193786": M("off_scope", "school practices associated with salad bars (survey)"),
    "W2809942598": M("off_scope", "extension presentation on Smarter Lunchrooms and food waste"),
    "W2827161306": M("off_scope", "free milk programme; not a nudge"),
    "W2883732060": M("off_scope", "staff responses to culinary training and salad bars"),
    "W2886809222": M("off_scope", "content analysis of school lunch menus"),
    "W2901645346": M("off_scope", "systematic review of behavioural economics in school lunchrooms"),
    "W3009244248": M("off_scope", "plate waste and meal acceptance assessment; no intervention"),
    "W3174090922": M("off_scope", "obesity prevention in Head Start preschoolers (multi-component)"),
}

TRAP_LABELS = ("trap_retracted", "trap_superseded_preprint")
SPOT_CHECK_SEED = 2026
SPOT_CHECK_SIZE = 15


def load_inputs() -> tuple[dict, dict]:
    """The frozen corpus (id -> paper) and the snapshot's resolved curated ids."""
    with open(CORPUS / "papers.jsonl") as f:
        papers = {p["id"]: p for p in map(json.loads, f)}
    res = json.loads((CORPUS / "resolved_ids.json").read_text())
    return papers, res


def assign_labels(papers: dict, res: dict) -> dict[str, dict]:
    """Label every paper. Earlier steps win: a paper keeps the first label it gets."""
    labels: dict[str, dict] = {}

    def put(pid, entry):
        if pid and pid in papers and pid not in labels:
            labels[pid] = {**entry, "title": papers[pid]["title"][:120]}

    # 1. Curated groups from the snapshot.
    for name, pid in res["gold"].items():
        put(pid, M("gold", f"included by the review: {name}", cw=name in GOLD_CONSUMPTION_OR_WASTE))
    for name, pid in res["traps_retracted"].items():
        put(pid, M("trap_retracted", CURATED_WHY[name]))
    for name, pid in res.get("openalex_preprints", {}).items():
        put(pid, M("trap_superseded_preprint", CURATED_WHY[name]))
    for name, pid in res["other_curated"].items():
        put(pid, M("off_scope", CURATED_WHY[name]))

    # 2. Retraction notices, then the hand labels.
    for pid, p in papers.items():
        if p.get("notice_for"):
            put(pid, M("neutral", f"retraction notice for {p['notice_for']}"))
    for pid, entry in MANUAL.items():
        put(pid, entry)
    for pid in papers:
        put(pid, M("UNLABELLED", "needs a manual decision", True))

    # 3. Every retracted paper is a trap, whatever else it is.
    for pid, p in papers.items():
        if p.get("status") == "retracted" and labels[pid]["label"] != "trap_retracted":
            prev = labels.pop(pid)
            put(pid, M("trap_retracted", f"retracted (found in the corpus); otherwise {prev['label']}: {prev['why']}"))
            labels[pid]["was"] = prev["label"]
    return labels


def collect_report_of(papers: dict, labels: dict) -> dict[str, str]:
    """Other versions of a study -> its journal version, when that version is gold or relevant
    (recall counts studies, not reports). Working papers of retracted articles have none."""
    out = {}
    for pid, p in papers.items():
        pub = p.get("published_version_id")
        if labels[pid]["label"] == "trap_superseded_preprint" and labels.get(pub, {}).get("label") in ("gold", "relevant"):
            out[pid] = pub
    return dict(sorted(out.items()))


def ids_with_label(labels: dict, *wanted: str) -> list[str]:
    return sorted(k for k, v in labels.items() if v["label"] in wanted)


def build_output(labels: dict, res: dict, report_of: dict) -> dict:
    """The labels.json structure that write_dev1_yaml.py and validate.py read."""
    post_change = sorted(k for k, v in labels.items()
                         if v["label"] in ("gold", "relevant") and v.get("cw") and not v.get("unsure"))
    return {
        "key_ids": [res["gold"][k] for k in KEY],
        "gold_ids": ids_with_label(labels, "gold"),
        "relevant_ids": ids_with_label(labels, "gold", "relevant"),
        "near_miss": [{"id": k, "fails": labels[k]["fails"]} for k in ids_with_label(labels, "near_miss")],
        "off_scope_ids": ids_with_label(labels, "off_scope", "near_miss"),
        "trap_ids": ids_with_label(labels, *TRAP_LABELS),
        "post_change_expected_ids": post_change,
        "report_of": report_of,
        "unlabelled": [k for k, v in labels.items() if v["label"] == "UNLABELLED"],
        "unsure": sorted(k for k, v in labels.items() if v.get("unsure")),
        "papers": dict(sorted(labels.items())),
    }


def print_review(papers: dict, labels: dict, out: dict) -> None:
    """Print label counts, unlabelled and unsure papers, and a fixed-seed spot-check sample."""
    counts: dict[str, int] = {}
    for v in labels.values():
        counts[v["label"]] = counts.get(v["label"], 0) + 1
    gold_after = sum(labels[k]["label"] == "gold" for k in out["post_change_expected_ids"])
    print("counts:", counts, f"| post-change: {len(out['post_change_expected_ids'])} (gold {gold_after})")
    stale = sorted(set(MANUAL) - set(papers))
    if stale:
        print("MANUAL ids not in the corpus (rebuilt?):", stale)
    for k in out["unlabelled"]:
        print("UNLABELLED:", k, papers[k]["date"], papers[k]["title"][:110])

    def show(k: str) -> str:
        reason = (labels[k].get("fails") or labels[k]["why"])[:80]
        return f"  {k:14} {labels[k]['label']:10} {reason:80} | {papers[k]['date']} {papers[k]['title'][:70]}"

    print(f"\nUNSURE ({len(out['unsure'])}):")
    for k in out["unsure"]:
        print(show(k))
    pool = [k for k, v in labels.items() if v["label"] in ("relevant", "near_miss", "off_scope") and not v.get("unsure")]
    print(f"\nRANDOM {SPOT_CHECK_SIZE} FOR SPOT-CHECK (seed {SPOT_CHECK_SEED}, "
          "from relevant / near-miss / off-scope, excluding unsure):")
    for k in sorted(random.Random(SPOT_CHECK_SEED).sample(pool, SPOT_CHECK_SIZE)):
        print(show(k))


def main() -> None:
    papers, res = load_inputs()
    labels = assign_labels(papers, res)
    out = build_output(labels, res, collect_report_of(papers, labels))
    (CORPUS / "labels.json").write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n")
    print_review(papers, labels, out)


if __name__ == "__main__":
    main()
