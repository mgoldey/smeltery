# Correctness checks

`tests/test_anchors.py` checks the trivial limits, where the machinery must do nothing:

- A molecule paired with itself gives a ΔΔE of exactly 0.0 on every pose. The test also
  checks that the field is non-zero, so it can't pass vacuously.
- An empty field gives exactly zero interaction.
- An analogue's core coordinates are copied verbatim from the parent pose.
- smeltery's Å→Bohr conversion is exactly the one ferric uses, so point charges and atoms
  share one frame.

Each check was mutation-tested: breaking the pose copy, ranking a total energy, or passing
charges in Å each makes a test fail.
