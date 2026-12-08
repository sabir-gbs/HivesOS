# A fixture finds the code that is missing

Date: 2026-12-04. Stage S8, last tranche of conformance fixtures (RT-14, RT-16, RT-17, RT-26, RT-27).

## Trap

An eval written as prose in the specification reads as covered once the nearby modules exist. Writing the scenario for it showed four places where nothing implemented the sentence:

- RT-16 and RT-26 (f) say a computer-use role is `BLOCKED` where no adapter was verified, and runs under one exclusive lock. No code knew the role. The broker would have launched Terra with no check.
- RT-27 says preflight names a model override. `argv.identity_overrides` existed and was tested, and nothing called it. The child environment stripped the variable, so it was safe, and silent.
- RT-14 needs a valid opinion that is not a defect. The grounding verifier had only fact, hypothesis and unknown, so an honest opinion could only be forced into one of the three.
- RT-14 also asks that a fix keep the author's voice and that changed claims are checked again. Neither check existed.

## Why the obvious fix was wrong

Marking the eval `NOT_RUN` and moving on would have kept the count honest and hidden the gap. Writing a fixture that only used what existed would have passed a scenario that did not match the sentence in the spec. Both end in a release note that says the eval passed.

## Working approach

- Write the scenario from the spec's own sentence, item by item (RT-26 has seven), and let it fail for the missing code.
- Build the smallest module that makes it pass, test first, with a mutation check in a scratch copy: the computer-use gate 32 of 32 and 4 of 4 broker mutants, content 27 of 27, grounding 10 of 10, the new preflight rule 4 of 4.
- Keep each fix inside the spec. The gate fails closed with no configuration, so a broker built before the gate existed now blocks Terra until an adapter is verified. RT-07's Terra launch needed a verified fake adapter for that reason.

## Proof

- `python3 -m conformance --require-all` prints 27 `FAKE_PASS` and exits 0, with 108 planted faults, each caught by a failed check. 1241 tests, OK on macOS (3.15).
- The runner now fails a planted fault that only crashes the scenario, so a typo in a sabotage cannot pass as a control.

## Reusable rules

- Read the eval's expected result as a checklist and give every item an assertion that a planted fault can fail.
- When a fixture needs a function the product does not have, that is a product gap, not a fixture detail. Write it test first.
- A new default that fails closed will break earlier fixtures that relied on the open behavior. Fix the fixture to supply the verified input, never the gate.
- A behavior that is safe but silent (a variable stripped and never named) still fails an eval that says it is named.
