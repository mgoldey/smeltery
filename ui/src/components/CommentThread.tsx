import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useCanDiscuss } from "../api/capabilities";
import { api, unwrap } from "../api/client";
import { stamp } from "./time";
import { commentsQuery } from "../api/queries";

/** Comments anchored to the run, a candidate (`candidate:<name>`) or a pose (`pose:<name>:<i>`). Text is text. */
export function CommentThread({
  runId,
  anchor,
  title,
}: {
  runId: string;
  anchor: string;
  title: string;
}) {
  const qc = useQueryClient();
  const canWrite = useCanDiscuss(); // a read-only Bench takes a comment
  const all = useQuery(commentsQuery(runId));
  const [body, setBody] = useState("");
  const add = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/runs/{run_id}/comments", {
          params: { path: { run_id: runId } },
          body: { anchor, body },
        }),
      ),
    onSuccess: () => {
      setBody("");
      return qc.invalidateQueries({ queryKey: ["comments", runId] });
    },
  });
  const markRead = useMutation({
    mutationFn: () =>
      unwrap(api.POST("/api/runs/{run_id}/comments/read", { params: { path: { run_id: runId } }, body: {} })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["comments", runId] }),
  });
  const mine = (all.data ?? []).filter((c) => c.anchor === anchor);
  const unread = (all.data ?? []).filter((c) => !c.read).length;
  const id = `comment-${anchor.replace(/[^a-zA-Z0-9]/g, "-")}`;
  return (
    <div className="thread" data-thread={anchor}>
      {mine.length ? (
        <ul className="comments">
          {mine.map((c) => (
            <li key={c.id}>
              <span className="comment-author">{c.author}</span>{" "}
              <span className="lede">
                {stamp(c.created_at)}
              </span>
              <p>{c.body}</p>
            </li>
          ))}
        </ul>
      ) : null}
      {/*
        Marking is a press rather than something that happens because the page rendered. A thread shows one
        anchor's comments and the mark covers the whole run, so rendering this one is not evidence that the rest
        were read; the count says how many, so the press is an answer to a number the reader can see.
      */}
      {/*
        Once per page, not once per thread. The mark covers the whole run, so a button on every candidate and every
        pose thread repeated the same count and did the same thing; the report page renders a thread per candidate
        and per pose, so that was the button many times over. It belongs on the run-level thread, where the whole
        discussion is.
      */}
      {anchor === "run" && unread > 0 ? (
        <button
          type="button"
          className="link-button"
          data-testid="mark-read"
          onClick={() => markRead.mutate()}
          disabled={markRead.isPending}
        >
          {markRead.isPending ? "Marking…" : `Mark ${unread} unread comment${unread === 1 ? "" : "s"} read`}
        </button>
      ) : null}
      {canWrite ? (
        <form
          className="comment-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (body.trim()) add.mutate();
          }}
        >
          <label htmlFor={id}>Comment on {title}</label>
          <textarea
            id={id}
            rows={2}
            value={body}
            onChange={(e) => setBody(e.target.value)}
          />
          <button type="submit" disabled={add.isPending || !body.trim()}>
            Add comment
          </button>
          {add.isError ? (
            <span className="field-error">{add.error.message}</span>
          ) : null}
        </form>
      ) : null}
    </div>
  );
}
