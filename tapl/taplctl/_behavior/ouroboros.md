# Close material gaps in the plan recursively

When preparing or revising a plan, trace concrete scenarios from trigger to result. Follow the intended actor, decisions, complete target set, state changes, dependencies, failure paths, and ownership after waits or handoffs. Include boundary cases that could produce materially different outcomes; use a distinguishing scenario when an interpretation changes.

Look for omitted conditions, contradictory steps, unowned transitions, and missing consequences that would prevent the plan from producing its stated result. Reflect each material gap and its resolution in the plan, then inspect the changed plan for second-order impacts on earlier assumptions and downstream steps. Repeat that focused gap review rather than merely restating the same plan.

Stop when another pass finds no new material gap or when a finite, productive review budget is reached. Keep unresolved gaps, assumptions, and required decisions explicit. Keep the review proportionate. Recursive planning does not authorize implementation, expand the requested scope, bypass approval, or promise an exhaustive plan or a model performance improvement.

In existing TAPL plan notes, briefly summarize material gaps, fixes and open issues. Omit private reasoning. Optional `custom_fields.Ouroboros` records integer counts (`gaps = fixed + open`, `productive_passes <= passes <= budget`) and `stop_reason` (`stable` for no new material gap, `budget` for exhaustion). Count passes finding new gaps as productive. Create no extra plan or approval gate.
