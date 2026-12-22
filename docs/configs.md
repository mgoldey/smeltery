# Configs beyond the minimal example

`smeltery run` reads one TOML file. The shipped examples add one section at a time:

- **`[field_dft_interaction]`** measures with KS-DFT instead of RHF (for example
  `functional = "PBE"`; [tier page](tiers/field_dft_interaction.md)). A config selects
  one of the two, never both. D3(BJ) is recorded per pose as `E_d3` and doesn't enter ΔE_int,
  because at a fixed geometry it's the same in and out of the field.
- **`[docking]`** (`examples/mwe_docking.toml`, needs the `docking` and `posebusters` extras)
  docks the parent with Vina and pairs the analogues to its docked poses. `[gates]` runs
  PoseBusters, an MMFF energy and strain record, and an xtb energy record before the SCFs.
  `[poses] relax_unmapped = true` relaxes only the new substituent, which otherwise fails
  PoseBusters at its junction with the copied core.
- **`[structure]`** (`examples/mwe_structure.toml`, same extras plus `pdb2pqr30`) starts
  from a target instead of a hand-prepared receptor. The structure can be a `.pdb` path, a
  PDB id, or an AlphaFold accession with `provider = "afdb"`; the last two need
  `allow_network = true`. smeltery prepares the receptor and centres the docking box on
  `center` or a `reference_ligand`. It cuts the point-charge field at `pocket_cutoff`, which
  is required because truncation is not monotone. Before any SCF it checks that the box,
  the field and the docked pose agree, and a failed check stops the run (exit 3).

  ```bash
  uv run --extra docking --extra posebusters smeltery run examples/mwe_structure.toml --out out
  ```

The config must state `[cut] floor` explicitly while `FieldInteraction`'s systematic floor is
unmeasured, and the run record notes this. The gates (parity, PoseBusters, and MMFF strain
when `[gates] max_strain_kcal` is set) either pass every candidate or stop the run. Only the
paired-ΔΔE cut removes candidates. `results.funnel` in the record gives each stage's
candidates in and out.
