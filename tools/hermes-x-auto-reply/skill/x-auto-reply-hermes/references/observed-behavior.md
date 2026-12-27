# Observed Runtime Behavior

Recorded from a live run on 2026-06-27 (window 06:00–09:00, model: deepseek-v4-flash, scrolls: 5, candidate limit: 10).

## Session Summary (2026-06-27)

| Metric | Value |
|--------|-------|
| Total cycles | 3 started, 2 fully completed |
| Total candidates scanned | 34 |
| Total targets selected by LLM | 9 |
| Total replies published | 5 (1 in C1, 3 in C2, 1 of 5 in C3) |
| Window duration | 06:00–09:00 (script started at 06:03) |
| Between-reply waits observed | 2056s, 2543s, 2117s (all within 1800–2700s range) |

## Cycle Timing (2026-06-27)

- **Cycle 1**: 06:03–06:05 (2 min) — 1 reply, fast cycle (only 1 target)
- **Cycle 2**: 06:05–07:23 (1h 18m) — 3 replies with ~34min and ~42min gaps
- **Cycle 3**: 07:23–ongoing — 5 targets, 1/5 posted by 07:24, then 35min gap

## Session Summary (2026-06-28, Sunday morning)

| Metric | Value |
|--------|-------|
| Total cycles | 1 started (06:06) |
| Total candidates scanned | 4 |
| Total targets selected by LLM | 2 |
| Total replies published | 1 (1st posted at 06:09, 2nd pending ~06:49) |
| Window duration | 06:00–09:00 (script started at 06:06) |
| Between-reply wait | 2424s (~40 min, within 1800–2700s range) |
| Candidate count context | Sunday morning — timeline had far fewer fresh tweets than weekday |

### Drafts (2026-06-28)

```
"bird!! tbh that explains a lot about my life choices"         → @@deriniko9
"omg yes his early 2000s hair was a whole mood 😭"              → @@walid (pending)
```

## Pitfalls Observed

- **Systematic `clicked-unconfirmed`** (2026-06-30, first occurrence): All 10/10 submit clicks failed — see `references/submit-failure-diagnosis.md` for the full analysis.
- **Non-BMP chars may disable submit button**: All failed drafts contained emoji. X may strip non-BMP characters and treat the text as empty, disabling the submit button. Test: try ASCII-only drafts.
- **`dailyLimit` not enforced**: Config had `dailyLimit: 1` but runner posted 5+ replies.

## Draft Examples (2026-06-27)

```
"i think i see a whale but now i'm second guessing myself hah"         → @@hajimekakeru
"they really did him dirty with this one 😭"                            → @@kirawontmiss
"ok but jessica alba being a soccer mom is my new favorite th"         → @@PicturesFoIder
"wait i'm so ready for them to throw hands again, that fight"          → @@DiscussingFilm
"jessica alba and her daughters watching the game together is"         → @@TouchlineX
```

## Session Summary (2026-07-01, morning cron, partial success)

| Metric | Value |
|--------|-------|
| Total cycles | 1 (2 phases: initial + recovery re-scan) |
| Total candidates scanned | 20 (10 per phase) |
| Total targets selected by LLM | 11 (6 + 5) |
| Total replies published | **2** |
| Successful publishes | 2 (toast confirmed) |
| Failed publishes | 2 (1 browser tab closed, 1 viewport error) |
| Skipped/unpublished | 7 (abandoned on recovery) |
| Window | 02:00–13:00, accelerated 02:29–04:29 (already past at 09:22 start) |
| Accelerated intervals used | None |
| Normal intervals observed | 2286s, 2236s, 2580s, 2075s |
| Vision analysis | Enabled — qwen3.6-plus described 8/10 images |

### Key Events

- **09:22** — Script start (accelerated window 02:29–04:29 already expired)
- **09:26** — @PopBase ✅ toast
- **10:05** — @Ava_starz ✅ toast
- **10:42** — Browser tab closed on 3rd draft — `WebDriverException: no such window`
- **10:47** — Recovered, re-scanned 10, re-selected 5
- **10:48** — @FabrizioRomano failed — `Element center is outside the viewport`
- Process exited (code 4294967295) during cooldown

### Drafts (Phase 1 — 6 selected)

```
"he's genuinely unstoppable this tournament 🔥"                 → @PopBase ✅
"okay but the necklace is everything 🔥"                          → @Ava_starz ✅
"okay but messi with spider-man is the collab i didn't know i"   → @alucard_again ❌ (tab closed)
"60 in 53 is actually ridiculous 😭🔥 he's not human"             → @FabrizioRomano (abandoned)
"okay yes 🔥 but also that jersey is everything"                 → @FATIMA_BOSCH (abandoned)
"ok but imagine the chaos if he actually showed up at lambeau"   → @Green Bay Packers (abandoned)
```

### Drafts (Phase 2 — 5 selected, all `attachPhoto: false`)

```
"that's genuinely insane, what a run 🔥"                          → @FabrizioRomano ❌ (viewport)
"living their best life honestly 😭✨"                             → @foxypolitics1 ❌
"this is so insane omg 🥹 full circle moment fr"                  → @AcervoCharts ❌
"okay but this lighting is doing something for me"                → @DiscussingFilm ❌
"no way, so excited!! 🏴‍☠️"                                     → @netflix ❌
```

### Photo Upload

**Not exercised** — all 5 drafts returned `attachPhoto: false`. 28 photos available.

### Recovery Observations

1. Tab closure → fresh scan (3 Phase 1 drafts **lost**)
2. Accelerated window re-randomized (two events logged)
3. Reply button coords `{top:841, left:344}` above viewport — nav wait insufficient
## Session Summary (2026-06-30, accelerated window, full failure)

| Metric | Value |
|--------|-------|
| Total cycles | 3 started, 3 fully completed |
| Total candidates scanned | 21 (C1: 5, C2: 8, C3: 8) |
| Total targets selected by LLM | 15 (C1: 4, C2: 4, C3: 7) |
| Total replies published | **0** |
| Successful publishes | **0** |
| Failed publishes | 10 (all `clicked-unconfirmed`) |
| Window | 02:00–13:00, accelerated 02:24–04:24 (2h) |
| Accelerated intervals used | 624s, 718s, 746s, 805s, 891s (all within 600–900s) |
| Normal intervals used before window | 2244s (outside accelerated window) |
| Vision analysis | Enabled, but **0 images found** in candidates across all 3 cycles |

### Key Observation: Systematic `clicked-unconfirmed`

Every submit attempt (10/10) across 3 cycles produced `clicked-unconfirmed` — the CDP `Input.dispatchMouseEvent` on the submit button landed at valid coordinates but X never showed a toast or closed the composer. The retry logic (re-query coordinates, re-click, wait for confirmation) did not help. All drafts contained non-BMP characters (emoji). All 10 drafts were correctly marked as failed rather than falsely reported as published.

### Candidate Landscape (2026-06-30 morning)

Scanned content during the 02:00–04:00 window was dominated by:
- **Sports**: Japan national team, Fabrizio Romano, FIFA World Cup
- **Pop culture**: Zel (anime/music), Dua Lipa, Tommy (mystery tweets)
- **Viral/meme**: Creepy.org, naiive (aging posts), TaraBull (retro fashion)

Notable: **No image posts were found** in any cycle — the timeline scrolling (5 scrolls) only returned text-only posts. This may be due to:
1. Low activity in the 02:00–04:00 overnight window
2. X algorithm favoring text posts during this time
3. Scroll depth insufficient for the sparse overnight timeline

### Draft Examples (2026-06-30)

All drafts contained emoji and were short (under 80 chars):

```
"no way they just did that 🇯🇵🔥"                              → @@jfa_samuraiblue
"wait sano's first world cup goal?? that's huge for japan omg" → @@FabrizioRomano
"i love them both but brazil miku hits different 🇧🇷"          → @@zel_kinne
"yesss let's go!! 🔥"                                          → @@kskgroup2017
"this is the energy i'm trying to manifest ✨"                 → @@DUALIPA
"haha i feel like we're all just waiting for the reveal 👀"    → @@TommyTweetz1
"hmm both? 😅"                                                 → @@justvickybaby
"lol my mom says it was all bell bottoms and bad hair 😂"      → @@TaraBull
```

### Photo Upload

**Not exercised** — all attempts failed at the submit phase before reaching photo upload logic. The `replyPhotoEnabled: true` config and 28 photos in `C:\Users\tangyk\Desktop\comment_photo` were ready but never triggered.

## Draft Examples (2026-06-27)

```
"i think i see a whale but now i'm second guessing myself hah"         → @@hajimekakeru
"they really did him dirty with this one 😭"                            → @@kirawontmiss
"ok but jessica alba being a soccer mom is my new favorite th"         → @@PicturesFoIder
"wait i'm so ready for them to throw hands again, that fight"          → @@DiscussingFilm
"jessica alba and her daughters watching the game together is"         → @@TouchlineX
```

## Session Summary (2026-07-01, morning cron, partial success)

| Metric | Value |
|--------|-------|
| Total cycles | 1 (2 phases: initial + recovery re-scan) |
| Total candidates scanned | 20 (10 per phase) |
| Total targets selected by LLM | 11 (6 + 5) |
| Total replies published | **2** |
| Successful publishes | 2 (toast confirmed) |
| Failed publishes | 2 (1 browser tab closed, 1 viewport error) |
| Skipped/unpublished | 7 (abandoned on recovery) |
| Window | 02:00–13:00, accelerated 02:29–04:29 (already past at 09:22 start) |
| Accelerated intervals used | None |
| Normal intervals observed | 2286s, 2236s, 2580s, 2075s |
| Vision analysis | Enabled — qwen3.6-plus described 8/10 images |

### Key Events

- **09:22** — Script start (accelerated window 02:29–04:29 already expired)
- **09:26** — @PopBase ✅ toast
- **10:05** — @Ava_starz ✅ toast
- **10:42** — Browser tab closed on 3rd draft — `WebDriverException: no such window`
- **10:47** — Recovered, re-scanned 10, re-selected 5
- **10:48** — @FabrizioRomano failed — `Element center is outside the viewport`
- Process exited (code 4294967295) during cooldown

### Drafts (Phase 1 — 6 selected)

```
"he's genuinely unstoppable this tournament 🔥"                 → @PopBase ✅
"okay but the necklace is everything 🔥"                          → @Ava_starz ✅
"okay but messi with spider-man is the collab i didn't know i"   → @alucard_again ❌ (tab closed)
"60 in 53 is actually ridiculous 😭🔥 he's not human"             → @FabrizioRomano (abandoned)
"okay yes 🔥 but also that jersey is everything"                 → @FATIMA_BOSCH (abandoned)
"ok but imagine the chaos if he actually showed up at lambeau"   → @Green Bay Packers (abandoned)
```

### Drafts (Phase 2 — 5 selected, all `attachPhoto: false`)

```
"that's genuinely insane, what a run 🔥"                          → @FabrizioRomano ❌ (viewport)
"living their best life honestly 😭✨"                             → @foxypolitics1 ❌
"this is so insane omg 🥹 full circle moment fr"                  → @AcervoCharts ❌
"okay but this lighting is doing something for me"                → @DiscussingFilm ❌
"no way, so excited!! 🏴‍☠️"                                     → @netflix ❌
```

### Photo Upload

**Not exercised** — all 5 drafts returned `attachPhoto: false`. 28 photos available.

### Recovery Observations

1. Tab closure → fresh scan (3 Phase 1 drafts **lost**)
2. Accelerated window re-randomized (two events logged)
3. Reply button coords `{top:841, left:344}` above viewport — nav wait insufficient
