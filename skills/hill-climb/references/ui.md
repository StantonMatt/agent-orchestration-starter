# UI

## Fix the comparison

Have the user choose **2–3 reference apps** as part of the contract approval.
Record what they are references for and capture authorized public/synthetic
states. Do not infer permission to change external app state or use live services.
Keep the original UI baseline, references, rubric and screenshot recipe frozen.

Agree the score aggregation, minimum useful effect and goal before scoring.
"Council scores it 9+" means **every member's overall score ≥9/10**;
do not let a high mean hide a dissenting member. Record per-category and per-member
scores as well as the aggregate. Missing scores are `no score`, never inferred.

Freeze a shot list crossing **light/dark × phone/desktop × empty/full/error**:
**12 shots per relevant screen**, with exact routes, viewports, fixture state,
scroll position and capture point. Include **375 px** phone width for the overflow
gate; choose desktop size from the actual users' flow. Record inapplicable states
in the contract rather than omitting difficult shots after seeing results.
Add essential interaction states to the fixed list before climbing.

Reuse the project's screenshot/browser tooling through
[delegate-work](../../delegate-work/SKILL.md) and its
[T3 route](../../delegate-work/references/t3-code.md). Capture baseline and candidate
with identical data, fonts and settled state. Never improve the grade by cropping
out failures, changing content density or selecting only flattering screenshots.

## Council

Use a read-only Theo-style council of two seats by default, through the existing
designer and advisor routes. Use the **Product review** row and Fable from **Advisors** in Models.
Agree any other membership changes with the user before approval, including
a reduced council when a selected member is unavailable.
Keep its membership/model/options fixed; a change needs a decision and calibration.

Start independent members together. Give each the same brief, frozen screenshot
set, baseline, references, rubric, target audience, permitted paths and current
checks. Do not show other members' judgments. New scoring passes use fresh tasks;
follow the host's completion and stable-input rules. Council members do no source
edits and start no workers, reviewers or review loops. They may read source to
locate a problem; their product score is not review-fix-loop approval.

Require this output from each member:

- Overall **/10** and **/10** for each of the seven categories below, with evidence
  tied to shot IDs and comparison with baseline and the reference apps.
- **MUST** and **SHOULD** fixes with `file:line`, observed problem, proposed remedy
  and affected shot/flow. Distinguish a blocker from a taste preference.
- **What we do better:** concrete advantages over the references worth preserving.
- Missing coverage, uncertainty and any hard-gate failure; no invented scores.

| Category | Judge |
| --- | --- |
| Typography | Legibility, type scale and weight; essential labels remain readable. |
| Hierarchy | Primary task, controls and information order are clear. |
| Spacing/density | Grouping, alignment and useful density at both screen sizes. |
| Color/contrast | Semantic consistency and accessible contrast in both themes. |
| Iconography | Consistent meaning, size and alignment; accessible names. |
| Consistency/polish | Existing component patterns, states and interaction details. |
| Clarity | Users can understand the task, status and next action without filler. |

## Calibrate and climb

Run blind A/A scoring of identical baseline captures, swapping their labels/order
between passes. Estimate spread per member/category and for the agreed aggregate.
Keep objective gate/check counts alongside subjective scores. If judge variance
exceeds the minimum useful effect, refine anchors or repeat scoring within the
preparation budget; do not climb until the measurement can resolve the change.

Diagnose from critique before proposing fixes. Pick one evidenced problem per
round and write "X should cut Y because Z"; for example, reduce navigation errors
by making the task's primary action visible. Record an observable mechanism
(successful task step, removed overflow or corrected contrast), separately from
the council score. Reject score-only changes with no supported product benefit.

Apply [the tweak and feature rules](../../delegate-work/SKILL.md#user-facing-features):
an existing-flow tweak gets its focused checks and live screenshot check;
a feature gets the full design/approval and product verification process.
Do not smuggle a feature into the initial contract as a cosmetic round.

Compare candidate vs last kept state, with blinded labels and alternating
presentation order. Validate council findings centrally, keep only the contracted
improvement with all gates passing, and resist scope creep. Final confirmation
uses more independent scoring passes against the original baseline. Report the
member-by-round score table, including `no score`, in the handback and any PR/MR.

## Hard gates

- Accessibility: the project's checks plus keyboard/focus, accessible controls
  and contrast for changed states. A better appearance score cannot waive them.
- **375 px overflow:** no unintended horizontal page overflow, clipped essential
  content or unreachable actions in every applicable shot/state.
- **No filler text:** follow [AGENTS.md](../../../instructions/AGENTS.md)'s UI rule;
  omit subheadings, taglines and helper text unless they supply essential meaning.
- Correct behavior and all approved states remain available. Walk the actual
  flow at the required sizes; screenshots and council opinions alone cannot prove it.
