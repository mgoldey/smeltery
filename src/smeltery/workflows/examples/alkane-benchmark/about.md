Runs PBE with and without D3(BJ) dispersion over 15 alkane conformer energies with coupled-cluster references, and says which is closer.
Needs only the base install: 99 s on 4 cores (18 structures of 14 to 20 atoms, one SCF each at def2-TZVP; the dispersion term is added to it, not recomputed), measured 2026-12-26 with ferric 0.1.0rc15.
PBE overestimates every one of the 15 (mean error +0.59 kcal/mol, worst +1.25), because the contacts that hold a kinked chain together are dispersion and PBE has none. With D3(BJ) the mean absolute error is 0.07 kcal/mol and the worst 0.18. The set can tell the two apart: +0.53 +/- 0.07.
To benchmark your own method, change `levels`. To use your own set, copy `aconf.toml` and replace its structures and entries.
