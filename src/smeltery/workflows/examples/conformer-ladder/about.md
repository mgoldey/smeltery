Finds the shapes of 2-aminoethanol by optimizing 40 of them with a force field, then only the promising ones with Hartree-Fock and then PBE-D3(BJ).
Needs only the base install: 2 min 47 s on 4 cores, nearly all of it the 8 PBE-D3(BJ)/def2-SVP optimizations, measured 2026-12-26 with ferric 0.1.0rc15. With the xtb binary on PATH, "gfn2" in place of "hf/sto-3g" is faster and a better judge.
7 distinct conformers are left. The lowest, whose OH points at the nitrogen, is the lowest at every level; the order below it is not the force field's, which put one of them 5.8 kcal/mol up where PBE-D3(BJ) has 4.3.
One survivor stood 2.3 kcal/mol up at HF/STO-3G against a window of 2.5, and the run says so: that window is about as tight as it should be.
