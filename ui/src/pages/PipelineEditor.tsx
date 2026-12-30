import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { api, unwrap, type Schemas } from "../api/client";
import { ladderQuery, paletteQuery, runConfigQuery } from "../api/queries";
import { BlockInspector } from "../components/editor/BlockInspector";
import { BlockPalette } from "../components/editor/BlockPalette";
import { Ladder } from "../components/editor/Ladder";
import { Shell } from "../components/Shell";

type BlockOutcome = Schemas["BlockOutcome"];

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/**
 * The pipeline editor: palette, ladder, inspector.
 *
 * The funnel's phases are fixed in code, so this screen has no wires and no free-form graph. Its one gesture is
 * choosing a PLACE in the ladder; the palette then says, of every block, whether it fits that place or why it does
 * not. The draft is TOML, as it is in the workspace: every edit goes through `POST /api/pipelines/edit` and comes
 * back as text, so this page holds no second copy of the pipeline's rules.
 *
 * Vocabulary, which the review settled: a PLACE is chosen, a BLOCK is selected. Nothing here is "valid"; a block
 * fits a place, or it does not.
 */
export function PipelineEditor() {
  const { name = "" } = useParams();
  const [search, setSearch] = useSearchParams();
  const qc = useQueryClient();
  const sourceRun = search.get("run");

  const doc = useQuery({
    queryKey: ["pipeline", name],
    queryFn: () => unwrap(api.GET("/api/pipelines/{name}", { params: { path: { name } } })),
  });
  const saved = doc.data?.toml;
  const [draft, setDraft] = useState<string | null>(null);
  const text = draft ?? saved ?? "";
  const latest = useRef(text);
  latest.current = text;
  const dirty = draft !== null && saved !== undefined && draft !== saved;

  // What reuse is projected against: the config the last run was executed from when the page was opened from one,
  // else the kept config. Either way the count is labelled with which it was, so it never reads as a live number.
  const runConfig = useQuery({ ...runConfigQuery(sourceRun), enabled: sourceRun !== null && sourceRun !== "" });
  const fromRun = sourceRun !== null && sourceRun !== "" && typeof runConfig.data?.text === "string";
  const baseline = fromRun ? (runConfig.data?.text ?? null) : (saved ?? null);

  const ladder = useQuery({
    ...ladderQuery(text, baseline, fromRun ? "last run" : "kept config"),
    enabled: saved !== undefined,
    placeholderData: keepPreviousData,
  });
  const chosen = search.get("at");
  const palette = useQuery({
    ...paletteQuery(text, chosen),
    enabled: saved !== undefined,
    placeholderData: keepPreviousData,
  });

  const put = useCallback(
    (key: string, value: string | null) =>
      setSearch(
        (prev) => {
          const next = new URLSearchParams(prev);
          if (value === null) next.delete(key);
          else next.set(key, value);
          return next;
        },
        { replace: true },
      ),
    [setSearch],
  );

  const [busy, setBusy] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);
  const edit = useCallback(
    async (op: "add" | "set", key: string, params: Record<string, unknown> | null) => {
      setBusy(true);
      try {
        const r = await unwrap(
          api.POST("/api/pipelines/edit", {
            body: { toml: latest.current, op, key, params, site: null, baseline_toml: null },
          }),
        );
        latest.current = r.toml;
        setDraft(r.toml);
        setEditError(null);
      } catch (e) {
        setEditError(message(e));
      } finally {
        setBusy(false);
      }
    },
    [],
  );

  const keep = useMutation({
    mutationFn: () =>
      unwrap(
        api.PUT("/api/pipelines/{name}", {
          params: { path: { name } },
          body: { toml: latest.current, base_sha256: doc.data?.sha256 ?? null },
        }),
      ),
    onSuccess: (d) => {
      qc.setQueryData(["pipeline", name], d);
      setDraft(null);
    },
  });

  const blocks = ladder.data?.blocks ?? [];
  const selectedKey = search.get("block");
  const selected = blocks.find((b) => b.key === selectedKey) ?? null;
  const labels = Object.fromEntries(blocks.map((b) => [b.key, b.label]));
  const disabled = busy || keep.isPending;
  const chosenPlace = palette.data?.chosen ?? null;

  return (
    <Shell>
      <div className="body">
        <main className="work" data-testid="pipeline-editor">
          <h1>
            Pipeline editor <span className="mono">{name}</span>
          </h1>
          <p className="lede">
            The funnel's phases are fixed, so blocks fill named places rather than wires. Choose a place in the
            ladder, then place a block that fits it. Edits are a draft until Keep writes them into the config.{" "}
            <Link to={`/pipelines/${encodeURIComponent(name)}${search.toString() ? `?${search}` : ""}`}>
              Back to the step workspace
            </Link>
            .
          </p>
          {doc.isError ? (
            <div className="banner" role="alert">
              {doc.error.message}
            </div>
          ) : null}
          {ladder.isError ? (
            <div className="banner" role="alert" data-testid="ladder-error">
              The ladder cannot be drawn: {message(ladder.error)}
            </div>
          ) : null}
          {editError ? (
            <div className="banner" role="alert" data-testid="edit-error">
              {editError}
            </div>
          ) : null}
          {keep.isError ? (
            <div className="banner" role="alert">
              Not kept: {keep.error.message}
            </div>
          ) : null}
          <p className="editor-actions">
            <button
              type="button"
              className="primary"
              disabled={!dirty || disabled}
              onClick={() => keep.mutate()}
              data-testid="keep"
            >
              {dirty ? "Keep these edits" : "Nothing to keep"}
            </button>{" "}
            <button type="button" disabled={!dirty || disabled} onClick={() => setDraft(null)}>
              Discard the draft
            </button>
          </p>
          <div className="editor-cols">
            {palette.data ? (
              <BlockPalette
                groups={palette.data.groups}
                chosen={chosenPlace}
                selected={selectedKey}
                disabled={disabled}
                onSelect={(key) => put("block", key)}
                onPlace={(key) => void edit("add", key, null)}
              />
            ) : (
              <p className="lede">Loading the blocks.</p>
            )}
            {ladder.data ? (
              <Ladder
                inputs={ladder.data.inputs}
                blocks={ladder.data.blocks}
                places={ladder.data.places}
                chosen={chosen}
                selected={selectedKey}
                disabled={disabled}
                onChoose={(id) => put("at", id)}
                onSelect={(key) => put("block", key)}
                onResolve={(o: BlockOutcome) => void edit("set", o.method, o.params)}
              />
            ) : (
              <p className="lede">Loading the ladder.</p>
            )}
          </div>
        </main>
        <BlockInspector
          block={selected}
          reuse={ladder.data?.reuse ?? { blocks: 0, of: 0, label: "kept config", basis: "nothing to compare with" }}
          labels={labels}
        />
      </div>
    </Shell>
  );
}
