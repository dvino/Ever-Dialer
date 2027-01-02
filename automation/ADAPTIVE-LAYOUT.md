# Adaptive in-call UI

The fork keeps its existing app ID and signer. The first adaptive update is
18.0.0.1 (upstream 18.0.0); versionCode advances from 21 to 22. Later official
releases retain their upstream versionName and a strictly increasing fork code.
The no-popups patch remains applied. No unrelated data/schema or permission
changes are made.

The adaptive patch covers ongoing-call buttons, all incoming-answer styles
(shared quick actions, named and direct buttons, measured sliders), call waiting,
the floating-call sheet and the two button previews. The fixed grid uses
1–3 columns based on actual available dp width, button size and font scale; pages
keep button order and the fixed hang-up action. Freeform positions stay user
controlled. Long strings wrap within independent cells; at extreme scale
ellipsis is preferred to overlapping or moving a neighbouring control.

The app's other fixed-size previews, dialog buttons and general navigation were
reviewed for obvious coupled-width patterns. They are outside this call UI fix;
do not change SMS/contact behavior, permissions, routing or database code for
a typography defect.

Tests: existing popup integration checks, fork version policy tests, and
AdaptiveCallLayoutPolicyTest in the Android unit-test suite. CI builds the signed
Github APK, verifies application ID and previous signer, and archives exact
source/diff/provenance. Test on a real device with Russian and English, default
and large font, narrow and wide layouts, all answer styles, ringing/ongoing/
waiting/overlay states, and freeform enabled/disabled. The CI/unit tests are not
a physical call-screen test.
