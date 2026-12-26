import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, unwrap, verdictLabel, type Schemas } from "../api/client";
import { Writable } from "../components/ReadOnly";
import { ImportBundle } from "../components/ImportBundle";
import { Shell } from "../components/Shell";
import { TaskInspector, WorkPanel } from "../components/WorkPanel";
import { latestRunOfPipeline, outName, pipelineHref, pipelineOfRun, pipelineUrl, runDate, runLabel } from "../components/runIdentity";
import { day } from "../components/time";
import { runsQuery } from "../api/queries";

type Prebuilt = Schemas["Prebuilt"];

/** One card per tier, in the order the API returned them, with each variant folded under the example it varies. */
export function groupPrebuilt(list: Prebuilt[]): { card: Prebuilt; variants: Prebuilt[] }[] {
  const cards = list.filter((p) => p.tier !== "variant").map((card) => ({ card, variants: [] as Prebuilt[] }));
  for (const p of list.filter((p) => p.tier === "variant")) {
    // A variant whose parent is not listed would otherwise vanish: show it as a card of its own rather than drop it.
    const under = cards.find((c) => c.card.name === p.variant_of);
    if (under) under.variants.push(p);
    else cards.push({ card: p, variants: [] });
  }
  return cards;
}

/** What each tier's card is headed, and the one line under that heading. The heading says what you are looking at:
 * "working pipeline" cannot head a card whose own verdict reads "does not resolve". */
const TIER_COPY: Record<string, { heading: string; lede: string }> = {
  start_here: {
    // Not "Start here": the section around all three ways is already headed that, and two headings of one name in
    // one region tell a screen reader nothing. This one says which example, and why it is the one.
    heading: "Start with this one",
    lede: "The teaching example: the whole six-step shape, small enough to re-run while you read it.",
  },
  teaches_unranked: {
    heading: "What an inconclusive result looks like",
    lede: "A finished, correct run that refuses to rank. Worth reading before you trust one that does.",
  },
  real_campaign: {
    heading: "Real campaigns",
    lede: "A full campaign kept as a record to read. Copy it to read the run; re-running it costs CPU-hours.",
  },
  method_question: {
    // These answer a question about a method rather than ranking candidates, so they have no verdict and no
    // candidates, and their results are read on their own page rather than in the Runs table.
    heading: "Questions about a method",
    lede: "Each asks one question about how a method behaves and answers it in a sentence. Minutes, not hours.",
  },
};

/** How a variant is introduced under the example it varies: the difference, not the name. */
const VARIANT_LABEL: Record<string, string> = {
  "benzoic-pbe": "also with DFT instead of RHF:",
  structure: "also from a raw PDB:",
  "azo-dyes": "also ranked by absorption band, not binding:",
};

/** The default name of a copy, so nobody has to name a thing they have not seen yet. Prefixed rather than the
 * packaged name itself: the copy is the reader's, and the name says so at a glance in the pipeline list. */
export function copyName(prebuilt: string): string {
  return `my-${prebuilt}`;
}

/** "name SMILES" per line; at least one analogue. */
export function parseAnalogues(text: string): { ok: boolean; candidates: Record<string, string>; why: string } {
  const candidates: Record<string, string> = {};
  for (const line of text.split("\n").map((l) => l.trim()).filter(Boolean)) {
    const [name, smiles, ...rest] = line.split(/\s+/);
    if (!name || !smiles || rest.length) return { ok: false, candidates, why: `"${line}": give a name and a SMILES` };
    candidates[name] = smiles;
  }
  const ok = Object.keys(candidates).length > 0;
  return { ok, candidates, why: ok ? "" : "at least one analogue" };
}

export function BenchHome() {
  const runs = useQuery(runsQuery());
  // A benchmark, a ladder or a reaction path. Listed apart from the runs above because every column there
  // describes a screen -- parent, candidates, verdict -- and says nothing about these, but listed in the same
  // place, because somebody looking for "my benchmark run" looks under Runs.
  const workflowRuns = useQuery({
    queryKey: ["workflow-runs"],
    queryFn: () => unwrap(api.GET("/api/workflow-runs")),
  });
  // `?task=<id>` opens that task's inspector on arrival, so launching a run can hand the user straight to the thing
  // they just started instead of to the top of this page with the Work panel somewhere below the fold.
  const [params] = useSearchParams();
  const [task, setTask] = useState<string | null>(params.get("task"));
  const studies = useQuery({ queryKey: ["studies"], queryFn: () => unwrap(api.GET("/api/studies")) });
  const campaigns = useQuery({ queryKey: ["campaigns"], queryFn: () => unwrap(api.GET("/api/campaigns")) });
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const pipelines = useQuery({ queryKey: ["pipelines"], queryFn: () => unwrap(api.GET("/api/pipelines")) });
  const [pipeName, setPipeName] = useState("");
  const [fromRun, setFromRun] = useState("");
  const newPipeline = useMutation({
    mutationFn: (rebuild?: boolean) =>
      unwrap(
        api.POST("/api/pipelines", {
          body: { name: pipeName.trim(), from_run: fromRun, ...(rebuild ? { rebuild_from_record: true } : {}) },
        }),
      ),
    onSuccess: (d) => {
      void qc.invalidateQueries({ queryKey: ["pipelines"] });
      navigate(pipelineUrl(d.name, { run: fromRun }));
    },
  });
  // A run whose config was not kept beside it cannot be copied. The server says so and says a rebuild is possible,
  // which would be a dead end without somewhere to ask: this is that somewhere.
  const canRebuild = newPipeline.isError && /rebuilt from the record instead/.test(newPipeline.error.message);
  const prebuilt = useQuery({ queryKey: ["prebuilt"], queryFn: () => unwrap(api.GET("/api/prebuilt")) });
  const [prebuiltName, setPrebuiltName] = useState<Record<string, string>>({});
  const startPrebuilt = useMutation({
    mutationFn: async (p: string) => {
      const name = (prebuiltName[p] ?? copyName(p)).trim();
      const made = await unwrap(api.POST("/api/pipelines", { body: { name, from_prebuilt: p } }));
      // The example run was copied into the new pipeline's folder, so the run store lists it: find its id now.
      const list = await qc.fetchQuery({ ...runsQuery(), staleTime: 0 });
      const mine = latestRunOfPipeline(made.name, list);
      return { name: made.name, runId: mine?.id ?? null };
    },
    onSuccess: ({ name, runId }) => {
      void qc.invalidateQueries({ queryKey: ["pipelines"] });
      void qc.invalidateQueries({ queryKey: ["runs"] });
      navigate(pipelineUrl(name, { run: runId, step: "measure" }));
    },
  });
  const [blank, setBlank] = useState({ name: "", campaign: "", parent: "", parentSmiles: "", analogues: "" });
  const analogues = parseAnalogues(blank.analogues);
  const blankReady =
    !!blank.name.trim() && !!blank.campaign.trim() && !!blank.parent.trim() && !!blank.parentSmiles.trim() && analogues.ok;
  const newBlank = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/pipelines", {
          body: {
            name: blank.name.trim(),
            blank: {
              campaign: blank.campaign.trim(),
              parent: blank.parent.trim(),
              candidates: { [blank.parent.trim()]: blank.parentSmiles.trim(), ...analogues.candidates },
            },
          },
        }),
      ),
    onSuccess: (d) => {
      void qc.invalidateQueries({ queryKey: ["pipelines"] });
      navigate(pipelineUrl(d.name, { step: "ligands" }));
    },
  });
  const field = (k: keyof typeof blank) => ({
    value: blank[k],
    onChange: (e: { target: { value: string } }) => setBlank((b) => ({ ...b, [k]: e.target.value })),
  });
  const create = useMutation({
    mutationFn: () => unwrap(api.POST("/api/campaigns", { body: { name, description: "" } })),
    onSuccess: (c) => {
      void qc.invalidateQueries({ queryKey: ["campaigns"] });
      navigate(`/campaigns/${c.id}`);
    },
  });
  return (
    <Shell>
      <div className="body">
        <main className="work">
          <h1>Bench</h1>
          <p className="lede">
            A pipeline is six steps from an active site to a ranked shortlist. Start one below, then edit its steps and
            run it. Finished runs are listed under Your work, and two of them <Link to="/compare">compare</Link>.
          </p>

          <Writable>
          <section className="start" aria-labelledby="start-h" role="region">
            <h2 id="start-h">Start here</h2>
            <div className="start-ways">
              <div className="start-way" data-way="prebuilt">
                <h3 className="start-step">
                  <span className="start-n">1</span> Copy an example pipeline
                </h3>
                <p className="lede">
                  You get your own copy to change; the original is never touched. Each one ships the finished run its
                  own config produced, so what you read is what you would get.
                </p>
                <div role="group" aria-labelledby="prebuilt-h">
                  <h4 id="prebuilt-h">Examples you can copy</h4>
                  {prebuilt.isError ? (
                    <div className="banner" role="alert">
                      Examples could not be listed: {prebuilt.error.message}
                    </div>
                  ) : (
                    <ul className="prebuilt-list">
                      {groupPrebuilt(prebuilt.data ?? []).map(({ card, variants }, i, all) => {
                        // A tier used to hold one card, so each card was headed with its tier's words. A tier
                        // that holds several (three different questions about a method are not variants of one
                        // another) would say the same heading and the same line over every one of them, which
                        // reads as three copies of one example. The tier's words are said once, on its first
                        // card; the rest are headed by their own name, which is what distinguishes them.
                        const first = all.findIndex((c) => c.card.tier === card.tier) === i;
                        const copy = first ? TIER_COPY[card.tier] : undefined;
                        return (
                        <li key={card.name} data-prebuilt={card.name} data-tier={card.tier}>
                          <div className="prebuilt-head">
                            <h5 className="prebuilt-tier">{copy?.heading ?? card.name}</h5>
                            {card.tier === "start_here" ? <span className="start-best">easiest</span> : null}
                            {card.tier === "real_campaign" ? (
                              // The copy is yours and editable; the badge is about the run, which cost CPU-hours.
                              // Copy it to read the record, not to press Run.
                              <span className="prebuilt-note" title="copy it to read the record, not to re-run it">
                                read-only reference
                              </span>
                            ) : null}
                          </div>
                          {copy ? <p className="lede prebuilt-why">{copy.lede}</p> : null}
                          <div className="prebuilt-name mono">{card.name}</div>
                          <div className="prebuilt-about">{card.about}</div>
                          {/* A method example ranks nothing, so it has no verdict to show. What it has is the
                              sentence its shipped run answered, and that is the reason to read one at all, so it
                              sits outside the fold: the answer is here before anyone spends the minutes to
                              reproduce it. */}
                          {card.answer ? (
                            <div className="prebuilt-teaches">
                              <strong>It answered:</strong> {card.answer}
                            </div>
                          ) : null}
                          <details className="prebuilt-more">
                            <summary>What it shows, and what it needs</summary>
                            <div className="prebuilt-teaches">{card.teaches}</div>
                            <div className="lede prebuilt-needs">{card.needs}</div>
                          </details>
                          <div className="prebuilt-go">
                            <label htmlFor={`prebuilt-name-${card.name}`}>Name of your copy</label>{" "}
                            <input
                              id={`prebuilt-name-${card.name}`}
                              className="mono"
                              value={prebuiltName[card.name] ?? copyName(card.name)}
                              onChange={(e) => setPrebuiltName((m) => ({ ...m, [card.name]: e.target.value }))}
                            />{" "}
                            <button
                              className={card.tier === "start_here" ? "primary" : undefined}
                              type="button"
                              disabled={startPrebuilt.isPending}
                              onClick={() => startPrebuilt.mutate(card.name)}
                            >
                              Start from {card.name}
                            </button>
                          </div>
                          {variants.map((v) => (
                            <div key={v.name} className="prebuilt-variant" data-prebuilt-variant={v.name}>
                              <div className="prebuilt-head">
                                <span className="prebuilt-also">{VARIANT_LABEL[v.name] ?? "also"}</span>{" "}
                                <strong className="mono">{v.name}</strong>
                              </div>
                              {/* A variant can be a different campaign, not a tweak of its card (azo-dyes under
                                  danuglipron-halogen), so it says what it is as the card does, not only its name. */}
                              <div className="prebuilt-about">{v.about}</div>
                              <details className="prebuilt-more">
                                <summary>What this one shows, and what it needs</summary>
                                <div className="prebuilt-teaches">{v.teaches}</div>
                                <div className="lede prebuilt-needs">{v.needs}</div>
                              </details>
                              <div className="prebuilt-go">
                                <label htmlFor={`prebuilt-name-${v.name}`}>Name of your copy</label>{" "}
                                <input
                                  id={`prebuilt-name-${v.name}`}
                                  className="mono"
                                  value={prebuiltName[v.name] ?? copyName(v.name)}
                                  onChange={(e) => setPrebuiltName((m) => ({ ...m, [v.name]: e.target.value }))}
                                />{" "}
                                <button
                                  type="button"
                                  disabled={startPrebuilt.isPending}
                                  onClick={() => startPrebuilt.mutate(v.name)}
                                >
                                  Start from {v.name}
                                </button>
                              </div>
                            </div>
                          ))}
                        </li>
                        );
                      })}
                    </ul>
                  )}
                  {startPrebuilt.isError ? <p className="field-error">{startPrebuilt.error.message}</p> : null}
                </div>
              </div>

              <div className="start-way" data-way="blank">
                <h3 className="start-step">
                  <span className="start-n">2</span> Start from your own molecules
                </h3>
                <p className="lede">
                  A parent and its analogues, with the steps placed but not yet filled in: you give the active site (a
                  PDB file, a prepared pocket, or charges placed by hand) on step 1.
                </p>
                <form
                  aria-label="New blank pipeline"
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (blankReady) newBlank.mutate();
                  }}
                >
                  <div className="controls">
                    <div>
                      <label htmlFor="blank-name">Pipeline name</label>
                      <input id="blank-name" className="mono" {...field("name")} />
                    </div>
                    <div>
                      <label htmlFor="blank-campaign">Campaign</label>
                      <input id="blank-campaign" {...field("campaign")} />
                    </div>
                    <div>
                      <label htmlFor="blank-parent">Parent name</label>
                      <input id="blank-parent" {...field("parent")} />
                    </div>
                    <div>
                      <label htmlFor="blank-parent-smiles">Parent SMILES</label>
                      <input id="blank-parent-smiles" className="mono" {...field("parentSmiles")} />
                    </div>
                  </div>
                  <label htmlFor="blank-analogues">Analogues, one per line: name, then SMILES</label>
                  <textarea id="blank-analogues" className="mono" rows={3} cols={60} {...field("analogues")} />
                  {blank.analogues.trim() && !analogues.ok ? <p className="field-error">{analogues.why}</p> : null}
                  <p>
                    <button type="submit" disabled={newBlank.isPending || !blankReady}>
                      New blank pipeline
                    </button>
                  </p>
                </form>
                {newBlank.isError ? <p className="field-error">{newBlank.error.message}</p> : null}
              </div>

              <div className="start-way start-way-aside" data-way="from-run">
                <h3 className="start-step">Or: continue from a finished run</h3>
                <p className="lede">
                  Copies the config that made that run, with its input files, under a name you choose. A run page's
                  "Open the pipeline" does the same thing for the run you are reading. The run itself is never
                  changed: running your copy writes a new run directory.
                </p>
                <form
                  className="controls"
                  aria-label="New pipeline"
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (pipeName.trim() && fromRun !== "") newPipeline.mutate(undefined);
                  }}
                >
                  <div>
                    <label htmlFor="pipeline-name">Pipeline name</label>
                    <input id="pipeline-name" className="mono" value={pipeName} onChange={(e) => setPipeName(e.target.value)} />
                  </div>
                  <div>
                    <label htmlFor="pipeline-from">Start from run</label>
                    <select id="pipeline-from" value={fromRun} onChange={(e) => setFromRun(e.target.value)}>
                      <option value="">choose a run</option>
                      {/* Campaign and digest alone made two rounds of one campaign indistinguishable here, and
                          this picker decides which run gets copied. The run directory says which is which. */}
                      {(runs.data ?? []).map((r) => (
                        <option key={r.id} value={r.id}>
                          {runLabel(r)}
                        </option>
                      ))}
                    </select>
                  </div>
                  <button type="submit" disabled={newPipeline.isPending || !pipeName.trim() || fromRun === ""}>
                    New pipeline
                  </button>
                </form>
                {newPipeline.isError ? <p className="field-error">{newPipeline.error.message}</p> : null}
                {canRebuild ? (
                  <p className="controls">
                    <button type="button" onClick={() => newPipeline.mutate(true)} disabled={newPipeline.isPending}>
                      Rebuild it from the record
                    </button>
                  </p>
                ) : null}
                {runs.data && runs.data.length === 0 ? <p className="empty-state">No runs yet to start from.</p> : null}
              </div>
            </div>
          </section>
          </Writable>

          <h2 className="section-break">Your work</h2>
          <section aria-labelledby="pipelines-h">
            <h3 id="pipelines-h">Pipelines</h3>
            {pipelines.isError ? (
              <div className="banner" role="alert">
                Pipelines could not be listed: {pipelines.error.message}
              </div>
            ) : pipelines.data && pipelines.data.length ? (
              <ul>
                {/* With no `?run=`, the Poses, Checks, dE_int and Cut views all report that the step has not run
                    and tell the user to open the pipeline from a run -- including for a copied example that
                    ships with a finished one. A pipeline's own runs live under its folder, so when there is one
                    this link carries it; when there is not, it stays a bare link rather than guess a run. */}
                {pipelines.data.map((n) => (
                  <li key={n}>
                    <Link className="mono" to={pipelineHref(n, runs.data)} data-pipeline={n}>
                      {n}
                    </Link>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="empty-state">No pipelines yet. Start one above.</p>
            )}
            <Writable>
              <ImportBundle />
            </Writable>
          </section>
          <section aria-labelledby="runs-h">
            <h3 id="runs-h">Runs</h3>
            {runs.isError ? (
              <div className="banner" role="alert">
                Runs could not be listed: {String(runs.error.message)}
              </div>
            ) : runs.isPending ? (
              // A header row over nothing was the first paint, which reads the same as "nothing has run yet".
              <p className="empty-state">Listing the runs…</p>
            ) : runs.data && runs.data.length === 0 ? (
              <p className="empty-state">
                Nothing has run yet. Start a pipeline above and press Run, or point Bench at a directory that already
                holds runs.
              </p>
            ) : (
              <table className="grid">
                <thead>
                  <tr>
                    <th>Campaign</th>
                    {/* Two rounds of one campaign used to differ only by digest and candidate count, which is
                        not how anyone recognises their own run. The out directory is: Bench names a launch's own
                        directory `<campaign>-<date>-<time>`, and a pipeline's runs sit under its folder. */}
                    <th>Run directory</th>
                    <th>Pipeline</th>
                    <th>Parent</th>
                    <th className="num">Candidates</th>
                    <th>Verdict</th>
                    <th>Digest</th>
                  </tr>
                </thead>
                <tbody>
                  {(runs.data ?? []).map((r) => {
                    const of = pipelineOfRun(r.path);
                    const when = runDate(r.path);
                    return (
                    <tr key={r.id}>
                      <td>
                        <Link to={`/run/${r.id}`}>{r.campaign ?? r.path}</Link>
                        {r.error ? <div className="field-error">{r.error}</div> : null}
                      </td>
                      <td className="mono" data-cell="where" title={r.path}>
                        {outName(r.path) || r.path}
                        {/* Only a directory Bench named itself carries a date. One the user typed does not, and
                            a file's mtime would be a different fact wearing this label. */}
                        {when ? <div className="lede">{when}</div> : null}
                      </td>
                      <td data-cell="pipeline">
                        {of ? (
                          <Link className="mono" to={pipelineHref(of, runs.data)}>
                            {of}
                          </Link>
                        ) : (
                          // A run launched into out/ records no pipeline name, by design: it keeps its own
                          // staged copy of the config instead. Naming a pipeline here would be a guess.
                          <span className="lede">none recorded</span>
                        )}
                      </td>
                      <td>{r.parent}</td>
                      <td className="num">{r.n_candidates ?? ""}</td>
                      <td>
                        <span className="status" data-state={r.verdict?.state}>
                          {verdictLabel(r.verdict)}
                        </span>
                      </td>
                      <td className="mono">{r.digest?.slice(0, 12)}</td>
                    </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
            {/* A benchmark, a ladder or a reaction path. They answer a question about a method rather than
                ranking candidates, so they get their own table: in the one above, parent, candidates and
                verdict would all be empty, which reads as a broken run rather than a different kind of one. */}
            {workflowRuns.data && workflowRuns.data.length > 0 ? (
              <>
                <h4 id="workflow-runs-h">Method runs</h4>
                <p className="lede">
                  Runs that answer a question about a method rather than ranking candidates: a benchmark against a
                  reference set, a ladder of optimizations, a reaction path.
                </p>
                <table className="grid" aria-labelledby="workflow-runs-h">
                  <thead>
                    <tr>
                      <th>Campaign</th>
                      <th>Kind</th>
                      <th>What it answered</th>
                      <th>Digest</th>
                    </tr>
                  </thead>
                  <tbody>
                    {workflowRuns.data.map((r) => (
                      <tr key={r.id} data-workflow-run={r.id}>
                        <td>
                          <Link to={`/workflow-run/${r.id}`}>{r.campaign ?? r.workflow}</Link>
                        </td>
                        <td>{r.workflow}</td>
                        {/* The run's own sentence, as it recorded it. A run that recorded none says so rather
                            than having this column invent one. */}
                        <td>{r.answer ?? <span className="lede">no answer recorded</span>}</td>
                        <td className="mono">{r.digest?.slice(0, 12)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            ) : null}
          </section>
          <WorkPanel selected={task} onSelect={setTask} />
          <div className="more">
          <section aria-labelledby="campaigns-h">
            <h3 id="campaigns-h">Notebooks</h3>
            {campaigns.data && campaigns.data.length ? (
              <ul>
                {campaigns.data.map((c) => (
                  <li key={c.id}>
                    <Link to={`/campaigns/${c.id}`}>{c.name}</Link>
                    <span style={{ color: "var(--ink-muted)" }}>
                      {" "}
                      {c.n_entries} {c.n_entries === 1 ? "entry" : "entries"} · {c.n_runs}{" "}
                      {c.n_runs === 1 ? "run" : "runs"} · updated {day(c.updated_at)}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="empty-state">No notebooks yet. Start one for a campaign below.</p>
            )}
            <Writable>
            <form
              className="controls"
              onSubmit={(e) => {
                e.preventDefault();
                if (name.trim()) create.mutate();
              }}
            >
              <div>
                <label htmlFor="campaign-name">Campaign name</label>
                <input id="campaign-name" value={name} onChange={(e) => setName(e.target.value)} />
              </div>
              <button type="submit" disabled={create.isPending || !name.trim()}>
                Start notebook
              </button>
            </form>
            </Writable>
          </section>
          <section aria-labelledby="studies-h">
            <h3 id="studies-h">Studies</h3>
            {studies.data && studies.data.length ? (
              <ul>
                {studies.data.map((m) => (
                  <li key={m}>
                    <Link className="mono" to={`/studies/${encodeURIComponent(m)}`}>
                      {m}
                    </Link>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="empty-state">
                No studies configured. Start Bench with <code>--study module.path</code> to show one.
              </p>
            )}
          </section>
          </div>
        </main>
        {task ? <TaskInspector id={task} onClose={() => setTask(null)} /> : null}
      </div>
    </Shell>
  );
}
