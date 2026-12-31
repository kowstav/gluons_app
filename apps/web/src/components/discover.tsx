"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { FormEvent, useCallback, useEffect, useId, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { countries } from "@/lib/countries";
import Icon from "./icon";
import { Alert, DISCOVERY_ID, Heading, Section, Tag, Waiting, human, usd } from "./business-ui";

type AnswerValue = string | number | boolean | string[];
type Choice = { id: string; label: string; description?: string | null; badge?: string | null };
type Question = {
  id: string; prompt: string; help?: string | null; input_type: "single_choice" | "multi_choice" | "text" | "number" | "boolean";
  choices: Choice[]; min_selected?: number; max_selected?: number; min?: number | null; max?: number | null;
  integer?: boolean; unit?: string | null; max_length?: number | null; format?: string | null; suggested_value?: string;
};
type Callout = { id: string; severity: string; title: string; message: string; requires_acknowledgement: boolean };
type Recommendation = {
  rank: number; archetype_id: string; display_name: string; tagline: string; score: number;
  fit_reasons: string[]; warnings: string[];
  capital_usd: { min: number; recommended: number; breakdown: { item: string; cost_usd: number }[] };
  time_to_first_revenue_days: { min: number; typical: number }; weekly_hours_min: number;
  recommended_stack: Record<string, string>;
  top_pitfalls: { id: string; severity: string; title: string; mitigation: string }[];
  estimates: { notice: string };
};
type Answer = { chain_id: string; question_id: string; value: unknown; prefilled: boolean };
export type Discovery = {
  discovery_session_id: string; status: string; stage: string; version: number;
  chain: { id: string; title: string; summary: string }; archetype_id: string | null; question: Question | null;
  progress: { answered_count: number; stage_answered_count: number; remaining_estimate: number };
  answers: Answer[]; warnings_acknowledged: { callout_id: string; title: string; severity: string }[];
  launch_plan_id: string | null; expires_at: string; notice: string;
  recommendations?: { recommendations: Recommendation[] };
  callouts?: Callout[]; pending_acknowledgement?: string[];
  existing_business?: { instruction: string };
};
type Pending = { question: Question; value: AnswerValue; callouts: Callout[]; ids: string[] };

const OPEN = ["in_progress", "ready_to_materialize"];
const CHANGED = "This discovery changed in another window or chat. The current question is shown below.";

function shown(value: unknown) {
  if (Array.isArray(value)) return value.map(human).join(", ");
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return human(value);
}

function severityTone(severity: string) {
  return severity === "critical" ? "red" : severity === "warning" ? "amber" : "neutral";
}

/** Server-led discovery: one question at a time, exactly as the server issues it. */
export function Discover({ organizationId, isOwner }: { organizationId: string; isOwner: boolean }) {
  const router = useRouter();
  const [state, setState] = useState<Discovery | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState<Pending | null>(null);
  const [raised, setRaised] = useState<Callout[]>([]);

  const show = useCallback(async (id?: string) => {
    if (id) {
      setState(await api<Discovery>(`/v1/discovery/sessions/${encodeURIComponent(id)}`, { expectedOrganization: organizationId }));
      return;
    }
    const list = await api<{ sessions: Discovery[] }>("/v1/discovery/sessions", { expectedOrganization: organizationId });
    setState(list.sessions.find(item => OPEN.includes(item.status)) || null);
  }, [organizationId]);

  useEffect(() => {
    if (!isOwner) { setLoading(false); return; }
    const requested = new URLSearchParams(window.location.search).get("session");
    show(requested && DISCOVERY_ID.test(requested) ? requested : undefined)
      .catch(err => setError((err as Error).message))
      .finally(() => setLoading(false));
  }, [show, isOwner]);

  async function run(work: () => Promise<void>) {
    setBusy(true);
    setError(null);
    setNotice("");
    try { await work(); }
    catch (err) {
      if (err instanceof ApiError && err.status === 409 && state) {
        // Another window or chat moved the cursor. Show the server's current question instead.
        setPending(null);
        setRaised([]);
        await show(state.discovery_session_id).catch(() => undefined);
        setNotice(CHANGED);
      } else {
        setError((err as Error).message);
      }
    } finally {
      setBusy(false);
    }
  }

  const start = () => run(async () => {
    setPending(null);
    setRaised([]);
    setState(await api<Discovery>("/v1/discovery/sessions", {
      method: "POST", body: {}, idempotent: true, expectedOrganization: organizationId,
    }));
  });

  const answer = (question: Question, value: AnswerValue, acknowledge: string[] = []) => run(async () => {
    if (!state) return;
    const next = await api<Discovery>(`/v1/discovery/sessions/${state.discovery_session_id}/answers`, {
      method: "POST", expectedOrganization: organizationId,
      body: { question_id: question.id, value, expected_version: state.version, acknowledge },
    });
    if (next.status === "acknowledgement_required") {
      setPending({ question, value, callouts: next.callouts || [], ids: next.pending_acknowledgement || [] });
      return;
    }
    setPending(null);
    setRaised((next.callouts || []).filter(item => !item.requires_acknowledgement));
    setState(next);
  });

  const revise = (questionId: string) => run(async () => {
    if (!state) return;
    setPending(null);
    setRaised([]);
    setState(await api<Discovery>(`/v1/discovery/sessions/${state.discovery_session_id}/revise`, {
      method: "POST", expectedOrganization: organizationId,
      body: { question_id: questionId, expected_version: state.version },
    }));
  });

  const materialize = () => run(async () => {
    if (!state) return;
    const result = await api<{ launch_plan_id: string }>(`/v1/discovery/sessions/${state.discovery_session_id}/materialize`, {
      method: "POST", expectedOrganization: organizationId, idempotencyKey: `materialize-${state.discovery_session_id}`,
    });
    router.push(`/blueprint/${encodeURIComponent(result.launch_plan_id)}`);
  });

  const heading = <Heading eyebrow="PLAN A NEW BUSINESS" title="Find the business that fits you."
    description="Answer one question at a time. Gluons ranks business types from your answers, then builds a 30-day plan with paused automations." />;
  if (!isOwner) return <>{heading}<Section title="Owner only">
    <p className="body-copy">Only the business owner can plan a new business. Ask the owner to start discovery.</p></Section></>;
  if (loading) return <>{heading}<Waiting label="Checking for an open discovery…" /></>;

  const question = state?.status === "in_progress" ? state.question : null;
  const ranked = state?.recommendations?.recommendations || [];
  const rankedIds = new Set(ranked.map(item => item.archetype_id));
  const showRanking = Boolean(question && ranked.length && question.choices.some(choice => rankedIds.has(choice.id)));

  return <>
    {heading}
    <Alert error={error} />
    {notice && <div className="notice-box" role="status"><Icon name="refresh" size={17} /><span>{notice}</span></div>}
    {!state && <Section title="Start discovery">
      <p className="body-copy">You will be asked about your goal, country, starting capital, weekly time and working style. Answers are planning input only. They grant no provider access, spending or business actions.</p>
      <button className="button primary" disabled={busy} onClick={() => void start()}>
        {busy ? "Starting…" : "Start discovery"}<Icon name="arrow" size={16} />
      </button>
      <p className="small-print"><Link className="text-button" href="/blueprint">View business blueprints</Link></p>
    </Section>}

    {state && <>
      <DiscoveryProgress state={state} />
      {raised.map(item => <CalloutNote key={item.id} callout={item} />)}
      {state.status === "expired" && <Section title="This discovery expired">
        <p className="body-copy">Unfinished discovery is kept for 30 days. Start again to plan a business.</p>
        <button className="button primary" disabled={busy} onClick={() => void start()}>Start a new discovery</button>
      </Section>}
      {state.status === "materialized" && state.launch_plan_id && <Section title="Your launch plan is ready">
        <p className="body-copy">This discovery already created a launch plan.</p>
        <Link className="button primary" href={`/blueprint/${state.launch_plan_id}`}>Open the blueprint<Icon name="arrow" size={16} /></Link>
      </Section>}
      {pending && <Acknowledge pending={pending} busy={busy} onAccept={() => void answer(pending.question, pending.value, pending.ids)}
        onReconsider={() => setPending(null)} />}
      {question && !pending && <>
        {showRanking && <section className="recommendation-list" aria-label="Top three recommendations">
          {ranked.map(item => <RecommendationCard key={item.archetype_id} item={item} busy={busy}
            onChoose={() => void answer(question, item.archetype_id)} />)}
          <p className="small-print">{ranked[0]?.estimates.notice}</p>
        </section>}
        <QuestionForm key={`${question.id}:${state.version}`} question={question} busy={busy}
          choices={showRanking ? question.choices.filter(choice => !rankedIds.has(choice.id)) : question.choices}
          heading={showRanking ? "Or choose something else" : undefined}
          onAnswer={value => void answer(question, value)} />
      </>}
      {state.status === "ready_to_materialize" && <Section title="Every question is answered">
        <p className="body-copy">Creating the plan adds a 30-day milestone checklist, a setup limited to this business type and its automations. The automations start paused. Nothing runs and no provider is contacted until you approve each one.</p>
        <button className="button primary" disabled={busy} onClick={() => void materialize()}>
          {busy ? "Creating…" : "Create launch plan"}<Icon name="arrow" size={16} />
        </button>
      </Section>}
      {state.existing_business && <div className="notice-box"><Icon name="link" size={17} />
        <span>You can also hand an existing workflow to Gluons from your assistant after this plan.</span></div>}
      <AnswerList state={state} busy={busy || Boolean(pending)} onRevise={questionId => void revise(questionId)} />
      <p className="small-print"><Icon name="shield" size={14} /> {state.notice} Expires {new Date(state.expires_at).toLocaleDateString()}.</p>
    </>}
  </>;
}

function DiscoveryProgress({ state }: { state: Discovery }) {
  const answered = state.progress.answered_count;
  const total = answered + state.progress.remaining_estimate;
  const percent = total ? Math.round(answered / total * 100) : 100;
  return <div className="discovery-progress">
    <div className="inline-between">
      <strong>{state.chain.title}</strong>
      <span className="subtle">{answered} answered{state.progress.remaining_estimate ? ` · about ${state.progress.remaining_estimate} left` : ""}</span>
    </div>
    <div className="discovery-track" role="progressbar" aria-label="Discovery progress" aria-valuemin={0}
      aria-valuemax={total} aria-valuenow={answered}><span style={{ width: `${percent}%` }} /></div>
    <p className="subtle">{state.chain.summary}</p>
  </div>;
}

function CalloutNote({ callout }: { callout: Callout }) {
  return <div className={callout.severity === "info" ? "notice-box" : "error-box"} role="note">
    <Icon name="alert" size={17} /><span><strong>{callout.title}.</strong> {callout.message}</span>
  </div>;
}

function QuestionForm({ question, choices, heading, busy, onAnswer }: {
  question: Question; choices: Choice[]; heading?: string; busy: boolean; onAnswer: (value: AnswerValue) => void;
}) {
  const headingId = useId();
  const [selected, setSelected] = useState<string[]>([]);
  const [text, setText] = useState(question.suggested_value ?? "");
  const [problem, setProblem] = useState("");
  const type = question.input_type;
  const options = type === "boolean" && !choices.length
    ? [{ id: "yes", label: "Yes" }, { id: "no", label: "No" }] as Choice[] : choices;
  const max = question.max_selected ?? options.length;
  if (heading && !options.length) return null;

  function toggle(id: string) {
    setProblem("");
    if (type !== "multi_choice") { setSelected([id]); return; }
    setSelected(current => current.includes(id) ? current.filter(item => item !== id) : [...current, id]);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (type === "single_choice" || type === "boolean") {
      if (!selected[0]) { setProblem("Choose an option."); return; }
      onAnswer(type === "boolean" ? selected[0] === "yes" : selected[0]);
    } else if (type === "multi_choice") {
      const min = question.min_selected ?? 1;
      if (selected.length < min) { setProblem(`Choose at least ${min}.`); return; }
      onAnswer(selected);
    } else if (type === "number") {
      const value = Number(text);
      if (!text.trim() || !Number.isFinite(value)) { setProblem("Enter a number."); return; }
      onAnswer(value);
    } else {
      const value = text.trim();
      if (!value) { setProblem("Enter an answer."); return; }
      onAnswer(question.format === "country_code" ? value.toUpperCase() : value);
    }
  }

  const choicesInput = ["single_choice", "multi_choice", "boolean"].includes(type);
  return <section className="panel question-panel">
    <div className="panel-heading"><h2 id={headingId}>{heading || question.prompt}</h2></div>
    <form className="panel-body" onSubmit={submit} noValidate>
      {question.help && !heading && <p className="body-copy">{question.help}</p>}
      {choicesInput && <fieldset className="choice-list" aria-labelledby={headingId}>
        {type === "multi_choice" && <p className="subtle">Choose {question.min_selected ?? 1} to {max}.</p>}
        {options.map(choice => {
          const checked = selected.includes(choice.id);
          return <label key={choice.id} className={`choice-card${checked ? " is-selected" : ""}`}>
            <input type={type === "multi_choice" ? "checkbox" : "radio"} name={question.id} value={choice.id} checked={checked}
              disabled={busy || (type === "multi_choice" && !checked && selected.length >= max)} onChange={() => toggle(choice.id)} />
            <span className="choice-text"><strong>{choice.label}</strong>{choice.description && <small>{choice.description}</small>}</span>
            {choice.badge && <Tag tone="green">{choice.badge}</Tag>}
          </label>;
        })}
      </fieldset>}
      {type === "number" && <label>{question.unit ? `Your answer (${question.unit})` : "Your answer"}
        <input type="number" inputMode="decimal" value={text} onChange={event => { setText(event.target.value); setProblem(""); }}
          min={question.min ?? undefined} max={question.max ?? undefined} step={question.integer ? 1 : "any"} disabled={busy} required />
      </label>}
      {question.format === "country_code" ? <label>Your answer
        <select value={text.toUpperCase()} onChange={event => { setText(event.target.value); setProblem(""); }} disabled={busy} required>
          <option value="" disabled>Choose a country</option>{countries().map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select>
      </label> : type === "text" && <label>Your answer
        <input value={text} onChange={event => { setText(event.target.value); setProblem(""); }} disabled={busy} required
          maxLength={question.max_length ?? 200} autoComplete="off" />
      </label>}
      {type === "text" && question.suggested_value && <p className="small-print">Suggested from your Business Passport. Change it if it is wrong.</p>}
      {problem && <p className="form-error" role="alert">{problem}</p>}
      <button className="button primary" disabled={busy}>{busy ? "Saving…" : "Continue"}<Icon name="arrow" size={16} /></button>
    </form>
  </section>;
}

function Acknowledge({ pending, busy, onAccept, onReconsider }: {
  pending: Pending; busy: boolean; onAccept: () => void; onReconsider: () => void;
}) {
  const [accepted, setAccepted] = useState<string[]>([]);
  const ready = pending.ids.every(id => accepted.includes(id));
  return <section className="panel question-panel" aria-labelledby="acknowledge-heading">
    <div className="panel-heading"><h2 id="acknowledge-heading">Before Gluons saves this answer</h2></div>
    <div className="panel-body">
      <p className="body-copy">Your answer to “{pending.question.prompt}” raises {pending.callouts.length === 1 ? "this warning" : "these warnings"}. It is not saved yet.</p>
      {pending.callouts.map(callout => <div key={callout.id} className="callout">
        <div className="inline-between"><strong>{callout.title}</strong><Tag tone={severityTone(callout.severity)}>{human(callout.severity)}</Tag></div>
        <p>{callout.message}</p>
        {callout.requires_acknowledgement && <label className="checkbox-label">
          <input type="checkbox" checked={accepted.includes(callout.id)} disabled={busy}
            onChange={event => setAccepted(current => event.target.checked
              ? [...current, callout.id] : current.filter(item => item !== callout.id))} />
          I understand this risk and want to keep my answer
        </label>}
      </div>)}
      <div className="button-row">
        <button className="button primary" disabled={busy || !ready} onClick={onAccept}>Accept and continue</button>
        <button className="button secondary" disabled={busy} onClick={onReconsider}>Choose differently</button>
      </div>
    </div>
  </section>;
}

function RecommendationCard({ item, busy, onChoose }: { item: Recommendation; busy: boolean; onChoose: () => void }) {
  const titleId = `recommendation-${item.archetype_id}`;
  return <article className="recommendation-card" aria-labelledby={titleId}>
    <div className="inline-between">
      <span className="eyebrow">#{item.rank}{item.rank === 1 ? " · BEST FIT" : ""}</span>
      <Tag tone="green">Fit {item.score}/100</Tag>
    </div>
    <h3 id={titleId}>{item.display_name}</h3>
    <p className="body-copy">{item.tagline}</p>
    <dl className="facts">
      <div><dt>Startup capital (estimate)</dt><dd>{usd(item.capital_usd.min)} to {usd(item.capital_usd.recommended)}</dd></div>
      <div><dt>First revenue (typical estimate)</dt><dd>{item.time_to_first_revenue_days.typical} days</dd></div>
      <div><dt>Weekly time</dt><dd>{item.weekly_hours_min}+ hours</dd></div>
    </dl>
    <details className="recommendation-detail">
      <summary>Capital breakdown</summary>
      <ul className="plain-list">{item.capital_usd.breakdown.map(line => <li key={line.item}>{line.item}: {usd(line.cost_usd)}</li>)}</ul>
    </details>
    <div className="stack-badges" aria-label="Recommended stack">
      {Object.entries(item.recommended_stack).map(([area, provider]) => <Tag key={area}>{human(provider)}</Tag>)}
    </div>
    {item.fit_reasons.length > 0 && <ul className="plain-list">{item.fit_reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>}
    {item.warnings.map(warning => <p key={warning} className="subtle"><Icon name="alert" size={14} /> {warning}</p>)}
    <h4>Top pitfalls and guardrails</h4>
    <ul className="plain-list">{item.top_pitfalls.map(pitfall => <li key={pitfall.id}><strong>{pitfall.title}.</strong> {pitfall.mitigation}</li>)}</ul>
    <button className="button primary" disabled={busy} onClick={onChoose} aria-label={`Continue setup with ${item.display_name}`}>
      Continue setup<Icon name="arrow" size={16} />
    </button>
  </article>;
}

function AnswerList({ state, busy, onRevise }: { state: Discovery; busy: boolean; onRevise: (questionId: string) => void }) {
  if (!state.answers.length) return null;
  const editable = OPEN.includes(state.status);
  return <details className="panel answer-list">
    <summary>Your answers ({state.answers.length})</summary>
    <ul className="plain-list">
      {state.answers.map(item => <li key={`${item.chain_id}:${item.question_id}`} className="inline-between">
        <span><span className="subtle">{human(item.question_id.replace(/^q_/, ""))}:</span> {shown(item.value)}</span>
        {editable && !item.prefilled && <button type="button" className="text-button" disabled={busy}
          aria-label={`Change answer to ${human(item.question_id.replace(/^q_/, ""))}`} onClick={() => onRevise(item.question_id)}>Change</button>}
      </li>)}
    </ul>
    {editable && <p className="small-print">Changing an answer asks it again, then every later question in order.</p>}
  </details>;
}
