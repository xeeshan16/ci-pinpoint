<!-- Output of: uv run python scripts/history_scan.py data/history-jobs.tsv --passing 3 (2026-12-31, no model). Passing runs are the newest at the time, so a rerun can pick others. -->

# Passing-run comparison (39 failed jobs, up to 3 passing runs, 2000-token budget)

- Jobs with at least one passing run found: 39 of 39
- Error lines in those jobs: 413; set aside 61, new 352
- Error-like excerpt lines a passing run also printed, before / after: 69 / 26 (jobs with any: 21 / 11)
- Jobs where nothing was new: 0
- Labelled cause in the excerpt, before / after: 33 / 33 of 34; still counted as new: 34

| job | passing (same commit) | error lines | set aside | new | new at the step's end | cause before → after | tokens before → after |
|---|---|---|---|---|---|---|---|
| [ci-pinpoint/actions/runs/51338474144/job/158607005193](https://github.com/xeeshan16/ci-pinpoint/actions/runs/51338474144/job/158607005193) | 3 (0) | 2 | 1 | 1 | 1 | L281 ✓ → ✓ | 540 → 337 |
| [ci-pinpoint/actions/runs/50494150377/job/155803122204](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50494150377/job/155803122204) | 2 (0) | 3 | 1 | 2 | 0 | L251 ✓ → ✓ | 846 → 643 |
| [ci-pinpoint/actions/runs/50301919612/job/155157915679](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50301919612/job/155157915679) | 3 (0) | 4 | 1 | 3 | 8 | L581 ✓ → ✓ | 1342 → 1139 |
| [ci-pinpoint/actions/runs/49112652744/job/151075785268](https://github.com/xeeshan16/ci-pinpoint/actions/runs/49112652744/job/151075785268) | 3 (0) | 1 | 1 | 0 | 1 | L341 ✓ → ✓ | 478 → 275 |
| [ci-pinpoint/actions/runs/42823926640/job/129856917565](https://github.com/xeeshan16/ci-pinpoint/actions/runs/42823926640/job/129856917565) | 3 (0) | 1 | 1 | 0 | 1 | unlabelled | 1636 → 1433 |
| [upgrade-impact/actions/runs/52526969189/job/162510383094](https://github.com/xeeshan16/upgrade-impact/actions/runs/52526969189/job/162510383094) | 3 (0) | 15 | 2 | 13 | 4 | L351 ✓ → ✓ | 1976 → 1988 |
| [kafka-llm-enricher/actions/runs/52756712701/job/163286920049](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52756712701/job/163286920049) | 3 (0) | 2 | 0 | 2 | 4 | L394 ✓ → ✓ | 1974 → 1974 |
| [kafka-llm-enricher/actions/runs/52756712701/job/163286920564](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52756712701/job/163286920564) | 3 (0) | 3 | 0 | 3 | 0 | L813 ✓ → ✓ | 537 → 537 |
| [kafka-llm-enricher/actions/runs/52756712701/job/163286920582](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52756712701/job/163286920582) | 3 (0) | 2 | 0 | 2 | 4 | L348 ✓ → ✓ | 1984 → 1984 |
| [kafka-llm-enricher/actions/runs/52756712701/job/163286920621](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52756712701/job/163286920621) | 3 (0) | 6 | 4 | 2 | 3 | L9973 ✓ → ✓ | 1993 → 1993 |
| [kafka-llm-enricher/actions/runs/52756001689/job/163284507438](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52756001689/job/163284507438) | 3 (0) | 6 | 4 | 2 | 3 | unlabelled | 1971 → 1987 |
| [kafka-llm-enricher/actions/runs/52756001689/job/163284507520](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52756001689/job/163284507520) | 3 (0) | 2 | 0 | 2 | 4 | unlabelled | 1966 → 1966 |
| [kafka-llm-enricher/actions/runs/52756001689/job/163284507635](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52756001689/job/163284507635) | 3 (0) | 3 | 0 | 3 | 0 | unlabelled | 526 → 526 |
| [kafka-llm-enricher/actions/runs/52756001689/job/163284507830](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52756001689/job/163284507830) | 3 (0) | 2 | 0 | 2 | 4 | unlabelled | 1989 → 1989 |
| [kafka-llm-enricher/actions/runs/52755768250/job/163283748422](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52755768250/job/163283748422) | 3 (0) | 2 | 0 | 2 | 4 | L290 ✓ → ✓ | 1990 → 1990 |
| [kafka-llm-enricher/actions/runs/52755768250/job/163283748789](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52755768250/job/163283748789) | 3 (0) | 6 | 4 | 2 | 3 | L6744 ✓ → ✓ | 1963 → 1992 |
| [kafka-llm-enricher/actions/runs/52755768250/job/163283748879](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52755768250/job/163283748879) | 3 (0) | 2 | 0 | 2 | 4 | L265 ✓ → ✓ | 2000 → 2000 |
| [kafka-llm-enricher/actions/runs/52755768250/job/163283749065](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52755768250/job/163283749065) | 3 (0) | 3 | 0 | 3 | 0 | L781 ✓ → ✓ | 514 → 514 |
| [kafka-llm-enricher/actions/runs/52113150364/job/161140569204](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52113150364/job/161140569204) | 3 (0) | 8 | 0 | 8 | 3 | L378 ✓ → ✓ | 1975 → 1975 |
| [kafka-llm-enricher/actions/runs/52113150364/job/161140569245](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/52113150364/job/161140569245) | 3 (0) | 11 | 4 | 7 | 3 | L9936 ✓ → ✓ | 1980 → 1971 |
| [kafka-llm-enricher/actions/runs/49545588943/job/152545901050](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/49545588943/job/152545901050) | 3 (0) | 7 | 0 | 7 | 0 | L938 ✓ → ✓ | 1088 → 1088 |
| [kafka-llm-enricher/actions/runs/49545588943/job/152545901513](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/49545588943/job/152545901513) | 3 (0) | 0 | 0 | 0 | 1 | L160 ✓ → ✓ | 203 → 203 |
| [kafka-llm-enricher/actions/runs/49545588943/job/152545901539](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/49545588943/job/152545901539) | 3 (0) | 5 | 0 | 5 | 9 | L418 ✓ → ✓ | 1976 → 1976 |
| [kafka-llm-enricher/actions/runs/49545588943/job/152545901610](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/49545588943/job/152545901610) | 3 (0) | 9 | 4 | 5 | 9 | L6880 ✓ → ✓ | 1980 → 1988 |
| [kafka-llm-enricher/actions/runs/49545588943/job/152545901655](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/49545588943/job/152545901655) | 3 (0) | 5 | 0 | 5 | 9 | L392 ✓ → ✓ | 1976 → 1976 |
| [kafka-llm-enricher/actions/runs/48064795545/job/147471871405](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/48064795545/job/147471871405) | 3 (0) | 10 | 4 | 6 | 9 | L7917 ✓ → ✓ | 1986 → 1973 |
| [kafka-llm-enricher/actions/runs/48064795545/job/147471871421](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/48064795545/job/147471871421) | 3 (0) | 2 | 0 | 2 | 0 | L234 ✓ → ✓ | 1998 → 1998 |
| [kafka-llm-enricher/actions/runs/40508708933/job/122204625037](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/40508708933/job/122204625037) | 3 (0) | 18 | 15 | 3 | 9 | L15612 ✓ → ✓ | 1989 → 2000 |
| [kafka-llm-enricher/actions/runs/40508708933/job/122204625292](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/40508708933/job/122204625292) | 3 (0) | 1 | 0 | 1 | 0 | L238 ✓ → ✓ | 1985 → 1985 |
| [kafka-llm-enricher/actions/runs/40330806643/job/121599413328](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/40330806643/job/121599413328) | 3 (0) | 9 | 1 | 8 | 0 | L1757 ✓ → ✓ | 1978 → 1986 |
| [kafka-llm-enricher/actions/runs/40330115135/job/121596980559](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/40330115135/job/121596980559) | 3 (0) | 6 | 1 | 5 | 1 | L2117 ✓ → ✓ | 1997 → 1986 |
| [kafka-llm-enricher/actions/runs/40196005593/job/121176855639](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/40196005593/job/121176855639) | 3 (0) | 174 | 6 | 168 | 4 | L4345 ✗ → ✗ | 1994 → 1987 |
| [kafka-llm-enricher/actions/runs/40097250912/job/120881977701](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/40097250912/job/120881977701) | 3 (0) | 5 | 0 | 5 | 0 | L258 ✓ → ✓ | 1970 → 1970 |
| [kafka-llm-enricher/actions/runs/39959129507/job/120432359277](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/39959129507/job/120432359277) | 3 (0) | 12 | 2 | 10 | 4 | L488 ✓ → ✓ | 1979 → 1964 |
| [kafka-llm-enricher/actions/runs/39784516064/job/119844028663](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/39784516064/job/119844028663) | 3 (0) | 17 | 3 | 14 | 3 | L544 ✓ → ✓ | 2000 → 2000 |
| [kafka-llm-enricher/actions/runs/39606139103/job/119242694853](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/39606139103/job/119242694853) | 3 (0) | 4 | 0 | 4 | 2 | L301 ✓ → ✓ | 1998 → 1998 |
| [kafka-llm-enricher/actions/runs/39605175086/job/119239402066](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/39605175086/job/119239402066) | 3 (0) | 20 | 2 | 18 | 9 | L512 ✓ → ✓ | 1996 → 1996 |
| [kafka-llm-enricher/actions/runs/39604787479/job/119238086845](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/39604787479/job/119238086845) | 3 (0) | 5 | 0 | 5 | 3 | L327 ✓ → ✓ | 1975 → 1975 |
| [kafka-llm-enricher/actions/runs/39604787479/job/119238087422](https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/39604787479/job/119238087422) | 3 (0) | 20 | 0 | 20 | 0 | L226 ✓ → ✓ | 1999 → 1999 |

