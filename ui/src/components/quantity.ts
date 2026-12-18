/** What a run's per-analogue difference is called. Every pocket-funnel run ranks on dE_int, so its difference is the
 * paired ΔΔE; a run that ranks on another per-pose quantity (an excited-state run's `target_offset_nm`) says so,
 * and is not paired pose by pose (its records combine the two SEMs). */
export function deltaLabel(quantity: string | undefined): string {
  return !quantity || quantity === "dE_int" ? "Paired ΔΔE" : `Δ ${quantity}`;
}
