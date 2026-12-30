import { useQuery } from "@tanstack/react-query";
import { whoamiQuery } from "./queries";

/**
 * What this server allows, from `/api/whoami` (the same query the shell uses).
 *
 * Three states, not two. While the query is in flight the answer is genuinely unknown, and the two plausible
 * defaults are both wrong in one direction: assuming writable flashes Run/Edit controls onto a read-only server
 * (a viewer clicks one and gets a 403), while assuming read-only flashes them *out* of a writable one. So callers
 * get `readOnly` for "known to refuse writes" and `known` for "the server has answered". Hide a write control
 * unless writing is known to be allowed (`!readOnly && known`); say "read-only" in the UI only when `readOnly`.
 */
export function useCapabilities(): { readOnly: boolean; known: boolean } {
  const q = useQuery(whoamiQuery());
  return { readOnly: q.data?.read_only === true, known: q.isSuccess };
}

/** True once the server has answered and said writes are allowed. The predicate a write control should use. */
export function useCanWrite(): boolean {
  const { readOnly, known } = useCapabilities();
  return known && !readOnly;
}

/**
 * True once the server has answered, whether or not it is read-only: the predicate for a comment or a proposal.
 *
 * Those two are the writes a read-only Bench accepts (`security.READ_ONLY_WRITES`), because they only record
 * what a reader said about a run and start no work. `useCanWrite` is the wrong gate for them: it hid the comment
 * box on exactly the server a shared demo runs on, which left a reader able to read a discussion and not join it.
 */
export function useCanDiscuss(): boolean {
  return useCapabilities().known;
}
