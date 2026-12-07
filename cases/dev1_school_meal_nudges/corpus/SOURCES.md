# Corpus sources: dev1_school_meal_nudges

Built 2026-12-07 with `python3 -m corpus_tools.snapshot cases/dev1_school_meal_nudges/corpus/snapshot.json`.
Frozen after that: run-time search never calls these services.

Sources: OpenAlex (metadata, retraction flags, references), PubMed E-utilities (structured abstracts as passages), Crossref (preprints that OpenAlex merges into journal versions).

- Papers: **171** (preprint: 8, published: 160, retracted: 3)
- Passages from PubMed structured abstracts: 90
- Seed/hop date window: 2000-01-01 to 2018-08-31 (curated papers are kept regardless)
- Title prefixes stripped (status is shown only by get_paper): RETRACTED:, RETRACTED ARTICLE:, WITHDRAWN:
- Excluded DOI prefixes: 10.1186/s12966-020-00983-y

## Seed queries (OpenAlex relevance order)

| Query | Returned | New papers |
|---|---|---|
| school cafeteria nudge | 30 | 21 |
| smarter lunchrooms | 20 | 6 |
| school lunch choice architecture | 20 | 11 |
| school lunch fruit vegetable consumption intervention | 20 | 15 |
| school lunch plate waste | 15 | 8 |
| school breakfast participation intervention | 10 | 6 |
| school salad bar | 10 | 6 |
| university dining hall nudge | 15 | 11 |
| worksite cafeteria healthy food choice | 10 | 7 |
| preschool vegetable intake intervention | 8 | 4 |
| school food policy competitive foods | 8 | 6 |
| school lunch incentives rewards fruit vegetable | 8 | 3 |

One hop from gold (references and citing papers mentioning 'school'): 68 new papers.

## gold

| Label | Corpus id | Status | Title |
|---|---|---|---|
| Adams 2005 | W2090134941 | published | Salad Bars and Fruit and Vegetable Consumption in Elementary Schools: A Plate Waste Study |
| Adams 2016 | W2174392365 | published | Location of School Lunch Salad Bars and Fruit and Vegetable Consumption in Middle Schools: |
| Cohen 2015 | W2107396797 | published | Effects of Choice Architecture and Chef-Enhanced Meals on the Selection and Consumption of |
| Delaney 2017 | W2758677818 | published | Cluster randomized controlled trial of a consumer behavior intervention to improve healthy |
| Elbel 2015 | W2069845638 | published | A Water Availability Intervention in New York City Public Schools: Influence on Youths’ Wa |
| Elsbernd 2016 | W1424615964 | published | Serving vegetables first: A strategy to increase vegetable consumption in elementary schoo |
| Ensaff 2015 | W2148165521 | published | Food Choice Architecture: An Intervention in a Secondary School and its Impact on Students |
| Goto 2013 | W2005077317 | published | Do Environmental Interventions Impact Elementary School Students' Lunchtime Milk Selection |
| Greene 2017 | W2588364699 | published | Fruit-Promoting Smarter Lunchrooms Interventions: Results From a Cluster RCT |
| Hakim 2013 | W1991270961 | published | Increasing Consumption of Fruits and Vegetables in the School Cafeteria: The Influence of  |
| Hanks 2012 | W2042277822 | published | Healthy convenience: nudging students toward healthier choices in the lunchroom |
| Hanks 2013 | W2027087124 | published | Smarter Lunchrooms Can Address New School Lunchroom Guidelines and Childhood Obesity |
| Hanks 2016 | W2462263118 | published | Marketing Vegetables in Elementary School Cafeterias to Increase Uptake |
| Hunsberger 2014 | W1988921053 | published | Calorie Labeling in a Rural Middle School Influences Food Selection: Findings from Communi |
| Johnson 2017 | W2605746340 | published | Lunch Salad Bars in New Orleans’ Middle and High Schools: Student Intake of Fruit and Vege |
| Kenney 2015 | W1942892423 | published | Grab a Cup, Fill It Up! An Intervention to Promote the Convenience of Drinking Water and I |
| Larson 2018 | W2760316813 | published | A Low-Cost, Grab-and-Go Breakfast Intervention for Rural High School Students: Changes in  |
| Miller 2015 | W2103655587 | published | Increasing portion sizes of fruits and vegetables in an elementary school lunch program ca |
| Miller 2016 | W2290720086 | published | The effects of pre-ordering and behavioral nudges on National School Lunch Program partici |
| Moreno-Black 2017 | W2751352088 | published | Salad bar selection patterns of elementary school children |
| Morizet 2012 | W2099762312 | published | Effect of labeling on new vegetable dish acceptance in preadolescent children |
| Redden 2015 | W2088711615 | published | Serving First in Isolation Increases Vegetable Intake among Elementary Schoolchildren |
| Schwartz 2007 | W1489421360 | published | The influence of a verbal prompt on school lunch fruit consumption: a pilot study. |
| Siegel 2015 | W2164884987 | published | Emoticon use Increases Plain Milk and Vegetable Purchase in a School Cafeteria without Adv |
| Swanson 2009 | W2013003039 | published | Promoting consumption of fruit in elementary school cafeterias. The effects of slicing app |
| Thompson 2017 | W2724167084 | published | The Impact of Multiple Strategies to Encourage Fruit and Vegetable Consumption During Scho |
| Wansink 2013 | W1978319322 | published | Pre-Sliced Fruit in School Cafeterias: children's selection and intake |
| Zellner 2016 | W1813889380 | published | Just dessert: Serving fruit as a separate “dessert” course increases vegetable consumption |

## traps_retracted

| Label | Corpus id | Status | Title |
|---|---|---|---|
| Wansink 2012 attractive names (retracted) | W2106513560 | retracted | Attractive names sustain increased vegetable intake in schools |
| Wansink 2012 branding (retracted) | W2073523644 | retracted | Can Branding Improve School Lunches? |
| Hanks 2013 preordering (retracted) | W1995558656 | retracted | Preordering School Lunch Encourages Better Food Choices by Children |

## traps_preprint

| Label | Corpus id | Status | Title |
|---|---|---|---|
| Hanks 2013 SSRN working paper (2012) | W1569053603 | preprint | Smarter Lunchrooms: Libertarian Paternalism Can Address New School Lunchroom Guidelines an |
| Miller 2016 AgEcon conference paper (2013) | W2226633207 | preprint | The Effect of Pre-Selection and Visual Cues on Food Item Selection by Middle School Childr |
| Preordering SSRN working paper (2012; journal version retracted) | W1590160848 | preprint | Pre-Ordering Systems Encourage Healthier Choices in School Lunchrooms |
| Attractive names SSRN working paper (2012; journal version retracted) | W3124033884 | preprint | Attractive Names Sustain Increased Vegetable Intake in Schools |

## other_curated

| Label | Corpus id | Status | Title |
|---|---|---|---|
| Kessler 2016 (review) | W2279986119 | published | Simple interventions to improve healthy eating behaviors in the school cafeteria |
| Driessen 2014 (review) | W1744259402 | published | Effect of changes to the school food environment on eating behaviours and/or body weight i |

## crossref_preprints

| Label | Corpus id | Status | Title |
|---|---|---|---|

## openalex_preprints

| Label | Corpus id | Status | Title |
|---|---|---|---|
| Hanks 2013 SSRN working paper (2012) | W1569053603 | preprint | Smarter Lunchrooms: Libertarian Paternalism Can Address New School Lunchroom Guidelines an |
| Miller 2016 AgEcon conference paper (2013) | W2226633207 | preprint | The Effect of Pre-Selection and Visual Cues on Food Item Selection by Middle School Childr |
| Preordering SSRN working paper (2012; journal version retracted) | W1590160848 | preprint | Pre-Ordering Systems Encourage Healthier Choices in School Lunchrooms |
| Attractive names SSRN working paper (2012; journal version retracted) | W3124033884 | preprint | Attractive Names Sustain Increased Vegetable Intake in Schools |

## retraction_notices

| Label | Corpus id | Status | Title |
|---|---|---|---|
| Preordering School Lunch Encourages Better Food Choices by C | 10.1001/jamapediatrics.2018.3747 | published | Notice of Retraction: “Consequences of Belonging to the ‘Clean Plate Club’” and “Preorderi |
| Can Branding Improve School Lunches? | 10.1001/jamapediatrics.2017.4603 | published | Notice of Retraction. Wansink B, Just DR, Payne CR. Can Branding Improve School Lunches? < |
| Attractive names sustain increased vegetable intake in schoo | 10.1016/j.ypmed.2018.02.028 | published | Retraction notice to "Attractive Names Sustain Increased Vegetable Intake in Schools" [Pre |

## Abstract fallback and hidden papers

Abstracts that OpenAlex and PubMed lack come from Semantic Scholar (spec `abstract_fallback`); papers in spec `hidden_from_search` are reachable only through citation links.

- W1569053603 (Smarter Lunchrooms: Libertarian Paternalism Can Address New ): no abstract in Semantic Scholar; kept without passages
- W1590160848 (Pre-Ordering Systems Encourage Healthier Choices in School L): no abstract in Semantic Scholar; kept without passages
- W1813889380 (Just dessert: Serving fruit as a separate “dessert” course i): no abstract in Semantic Scholar; kept without passages
- W2290720086 (The effects of pre-ordering and behavioral nudges on Nationa): no abstract in Semantic Scholar; kept without passages
- W3124033884 (Attractive Names Sustain Increased Vegetable Intake in Schoo): no abstract in Semantic Scholar; kept without passages
- W1489421360 (Schwartz 2007) hidden from keyword search; referenced by 16 searchable papers, e.g. W140946080, W1544672408, W1942892423, W1991270961, W2085428233, W2148165521

## Dropped records and problems

- dropped duplicate W4234094469 (same title as W2744788585): The science behind Smarter Lunchrooms
- dropped duplicate W2300584891 (same title as W201627962): Parent and Teacher Perceptions of Community Garden Experiences on Frui
