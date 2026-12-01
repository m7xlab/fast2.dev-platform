/* eslint-disable @typescript-eslint/no-explicit-any */
import React, {
  FC,
  ReactElement,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react';
import { BsArrowDownCircle, BsArrowUpCircle } from 'react-icons/bs';
import dayjs from 'dayjs';
import {
  OverviewData,
  F2dqOverviewContext,
} from '../contexts/f2dqOverviewContext';
import { CodeFormatter } from '../partials';
import { useF2dqProject } from '../F2dqProjectContext';
import { api } from '@/lib/api';
import { useCapabilities } from '@/stores/auth';
import { DATE_FORMAT } from '../utils/helpers';

type activeViewTypes = 'monitored' | 'dbt' | 'timeline' | 'samples';

type TimelineArgs = {
  start_date?: string;
  end_date?: string;
  interval?: string;
  [key: string]: unknown;
};

function timelineArgsFromMeta(metaData: OverviewData['metaData']): TimelineArgs {
  if (!metaData) return {};
  const raw =
    (metaData.f2dq_args as TimelineArgs | undefined) || {};
  return raw && typeof raw === 'object' ? (raw as TimelineArgs) : {};
}

const MAX_WINDOW_DAYS = 93;

function defaultStartDate(): string {
  // The window defaults to the CURRENT MONTH, not a rolling
  // 7 days. A fresh regen should answer "how has this month gone?",
  // which is what the operator opens this panel to check. The fields
  // are deliberately NOT seeded from ``metaData.f2dq_args`` — the
  // engine records whatever window it last ran with (the demo project
  // has ``2010-01-01 → 2099-12-31``, a "compute everything" catch-all),
  // which is not a useful starting point for a new report. The last
  // run's actual window is shown as a hint below the controls.
  return dayjs().startOf('month').format(DATE_FORMAT);
}

function defaultEndDate(): string {
  // Today rather than end-of-month: the window is a data filter and a
  // future ``end_date`` would only ever add empty buckets.
  return dayjs().format(DATE_FORMAT);
}

const Settings: FC = (): ReactElement => {
  const [toggleAccordion, setToggleAccordion] = useState<number | null>(0);

  const [activeView, setActiveView] = useState<activeViewTypes>('monitored');
  // RBAC — regenerating is a "run" capability (Administrators + Users),
  // not an admin-only one; Viewers get the read-only notice below.
  const { canRun, canEditSchedule } = useCapabilities();

  const overview: OverviewData = useContext(F2dqOverviewContext);
  const { monitoredData, metaData } = overview;
  const { name: projectName } = useF2dqProject();

  const savedArgs = useMemo(() => timelineArgsFromMeta(metaData), [metaData]);

  const [startDate, setStartDate] = useState<string>(defaultStartDate);
  const [endDate, setEndDate] = useState<string>(defaultEndDate);
  const [interval, setInterval] = useState<string>('days:1');

  // Only the interval is carried over from the last run. The
  // DATES are not: ``f2dq_args`` records whatever window the engine
  // last executed with (``2010-01-01 → 2099-12-31`` in the demo), and
  // seeding the controls from that hid the "current month" default
  // behind a catch-all. The last window is surfaced as a hint under
  // the controls instead.
  useEffect(() => {
    if (savedArgs.interval) {
      setInterval(String(savedArgs.interval));
    }
  }, [savedArgs.interval]);
  const [regenState, setRegenState] = useState<
    'idle' | 'running' | 'ok' | 'error'
  >('idle');
  const [regenError, setRegenError] = useState<string | null>(null);

  const [samplesEnabled, setSamplesEnabled] = useState<boolean | null>(null);
  const [samplesState, setSamplesState] = useState<'idle' | 'saving' | 'error'>('idle');
  const [samplesError, setSamplesError] = useState<string | null>(null);

  useEffect(() => {
    if (!projectName) return undefined;
    let cancelled = false;
    api
      .get<{ table_samples_enabled?: boolean }>(`/api/f2dq/projects/${encodeURIComponent(projectName)}`)
      .then((res) => { if (!cancelled) setSamplesEnabled(res?.table_samples_enabled !== false); })
      .catch(() => { if (!cancelled) setSamplesEnabled(null); });
    return () => { cancelled = true; };
  }, [projectName]);

  const saveSamples = useCallback(async (next: boolean) => {
    if (!projectName) return;
    setSamplesState('saving');
    setSamplesError(null);
    try {
      const res = await api.patch<{ table_samples_enabled?: boolean }>(
        `/api/f2dq/projects/${encodeURIComponent(projectName)}/settings`,
        { table_samples_enabled: next },
      );
      setSamplesEnabled(res?.table_samples_enabled !== false);
      setSamplesState('idle');
    } catch (err) {
      setSamplesState('error');
      setSamplesError(err instanceof Error ? err.message : String(err));
    }
  }, [projectName]);

  const toggleThisAccordion = useCallback(
    (index: number) => {
      setToggleAccordion(toggleAccordion === index ? null : index);
    },
    [toggleAccordion],
  );

  const renderF2dqInformation = () => {
    const result = [];

    for (let index = 0; index < monitoredData.length; index++) {
      const {
        anomalyDetector, columns, metrics, model, owners, timeFilter,
      } = monitoredData[index];

      const splitModel = model.replaceAll('`', '').split('.');
      const modelName = splitModel.pop();
      const modelPath = splitModel.join('.');

      result.push(
        <div
          className={`py-4 ${
            monitoredData.length !== index + 1 ? 'border-b' : 'border-b-0'
          }`}
          key={index}
        >
          <div
            role="presentation"
            className="flex cursor-pointer justify-between bg-card accordion-head"
            onClick={toggleThisAccordion.bind(null, index)}
          >
            <div>
              <h3 className="font-bold text-lg">{modelName}</h3>
              <p className="italic text-xs">{modelPath}</p>
            </div>

            {toggleAccordion === index ? (
              <BsArrowUpCircle size="1.25em" />
            ) : (
              <BsArrowDownCircle size="1.25em" />
            )}
          </div>
          <div
            className={`pr-10 pt-5 accordion-content text-sm ${
              toggleAccordion === index ? 'active' : ''
            }`}
          >
            <div className="mb-4">
              <p className="font-semibold">Anomaly detector: </p>
              <ul className="list-disc ml-4 mt-2">
                {Object.keys(anomalyDetector || {}).map((key) => (
                  <li key={key}>
                    {key}
                    {anomalyDetector[key] ? `: ${anomalyDetector[key]}` : ''}
                  </li>
                ))}
              </ul>
            </div>
            <div className="mb-4">
              <p className="font-semibold">Metrics: </p>
              <ul className="list-disc ml-4 mt-2">
                {Object.keys(metrics || {}).map((key) => (
                  <li key={key}>
                    {key}
                    {metrics[key] && Array.isArray(metrics[key]) ? `: ${metrics[key]}` : ''}
                    {metrics[key] && !Array.isArray(metrics[key]) ? (
                      <ul className="list-square ml-4 mt-2">
                        {Object.keys(metrics[key]).map((k: any) => (
                          <li key={k}>
                            {k}
                            {Array.isArray(metrics[key][k]) ? (
                              metrics[key]?.[k] ? `: ${metrics[key][k]}` : ''
                            ) : (
                              Object.keys(metrics[key][k] || {}).map((kk: any) => (
                                <ul className="list-disc ml-4" key={kk}>
                                  <li>
                                    {kk}
                                    {metrics[key]?.[k]?.[kk] ? `: ${metrics[key][k][kk]}` : ''}
                                  </li>
                                </ul>
                              ))
                            )}
                          </li>
                        ))}
                      </ul>
                    ) : ''}
                  </li>
                ))}
              </ul>
            </div>
            <div className="mb-4">
              <p className="font-semibold">Owners: </p>
              <ul className="list-disc ml-4 mt-2">
                {Object.keys(owners || {}).map((key) => {
                  const {
                    notify_channel: notifyChannel,
                    owner,
                    name,
                  } = owners?.[key] || {};
                  return (
                    <li key={key} className="mb-4">
                      {name}
                      <ul className="list-square ml-4 mt-2">
                        <li>{`channel: ${notifyChannel}`}</li>
                        <li>{`channel id: ${key}`}</li>
                        <li>{`position: ${owner}`}</li>
                      </ul>
                    </li>
                  );
                })}
              </ul>
            </div>
            <div className="mb-4">
              <p className="font-semibold">Columns: </p>
              {Array.isArray(columns) ? columns.join(', ') : ''}
            </div>
            <div className="mb-4">
              <p className="font-semibold">Time filter: </p>
              {timeFilter}
            </div>
          </div>
        </div>,
      );
    }
    return result.length ? result : (
      <p className="text-sm text-muted-foreground py-4">No monitored tables yet.</p>
    );
  };

  const renderDBTInformation = () => {
    const result = [];
    if (metaData) {
      let index = 0;
      const vars = metaData.project_dict?.vars || {};
      for (const [key, value] of Object.entries(vars)) {
        if (!key.includes('f2dq')) continue;

        result.push(
          <div
            className={`py-4 ${monitoredData.length !== index + 1 ? 'border-b' : 'border-b-0'
            }`}
            key={index}
          >
            <div
              role="presentation"
              className="flex cursor-pointer justify-between bg-card accordion-head"
              onClick={toggleThisAccordion.bind(null, index)}
            >
              <h3 className="font-bold text-lg">{key}</h3>

              {toggleAccordion === index ? (
                <BsArrowUpCircle size="1.25em" />
              ) : (
                <BsArrowDownCircle size="1.25em" />
              )}
            </div>
            <div
              className={`pr-10 pt-5 accordion-content text-sm ${toggleAccordion === index ? 'active' : ''
              }`}
            >
              <CodeFormatter
                code={(JSON.stringify(value, null, 3))}
                language="json"
                mode="light"
              />
            </div>
          </div>,
        );
        index += 1;
      }
    }
    return result.length ? result : (
      <p className="text-sm text-muted-foreground py-4">
        No f2dq vars in dbt_project.yml.
      </p>
    );
  };

  const windowDays = startDate && endDate
    ? dayjs(endDate).diff(dayjs(startDate), 'day') + 1
    : 0;
  const windowError = !startDate || !endDate
    ? 'Pick both dates.'
    : windowDays < 1
      ? 'The start date must be on or before the end date.'
      : windowDays > MAX_WINDOW_DAYS
        ? `This window is ${windowDays} days; the maximum is ${MAX_WINDOW_DAYS} days.`
        : dayjs(endDate).isAfter(dayjs(), 'day')
          ? 'The end date cannot be in the future.'
          : null;

  const applyTimeline = useCallback(async () => {
    if (!projectName || windowError) return;
    setRegenState('running');
    setRegenError(null);
    try {
      const res = await api.post<{ state?: string; error?: string | null }>(
        `/api/f2dq/projects/${encodeURIComponent(projectName)}/regenerate`,
        { start_date: startDate, end_date: endDate, interval },
      );
      if (res?.state === 'error') {
        setRegenState('error');
        setRegenError(res.error || 'Regenerate failed');
      } else {
        setRegenState('ok');
      }
    } catch (err) {
      setRegenState('error');
      setRegenError(err instanceof Error ? err.message : String(err));
    }
  }, [projectName, startDate, endDate, interval, windowError]);

  const inputCls = 'h-9 w-full rounded-md border border-border bg-background px-2.5 text-sm tabular-nums outline-none focus-visible:ring-2 focus-visible:ring-ring';

  const renderTimelineInformation = () => (
    <div className="max-w-2xl space-y-4">
      <div>
        <h3 className="text-sm font-semibold">Report generation window</h3>
        <p className="mt-1 text-sm text-muted-foreground">
          Date range used when regenerating the overview, alerts and test exports.
          Defaults to the current month; the maximum is
          {' '}
          {MAX_WINDOW_DAYS}
          {' '}
          days.
        </p>
      </div>
      <div className="grid gap-3 sm:grid-cols-[1fr_1fr_auto]">
        <label className="flex flex-col gap-1 text-xs font-medium text-muted-foreground">
          From
          <input type="date" className={inputCls} value={startDate} max={endDate || undefined} onChange={(e) => setStartDate(e.target.value)} />
        </label>
        <label className="flex flex-col gap-1 text-xs font-medium text-muted-foreground">
          To
          <input type="date" className={inputCls} value={endDate} min={startDate || undefined} max={dayjs().format(DATE_FORMAT)} onChange={(e) => setEndDate(e.target.value)} />
        </label>
        <label className="flex flex-col gap-1 text-xs font-medium text-muted-foreground">
          Interval
          <select className={`${inputCls} sm:w-32`} value={interval} onChange={(e) => setInterval(e.target.value)}>
            <option value="days:1">Daily</option>
            <option value="hours:1">Hourly</option>
          </select>
        </label>
      </div>
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <button type="button" className="rounded-md border border-border px-2 py-1 hover:bg-muted" onClick={() => { setStartDate(defaultStartDate()); setEndDate(defaultEndDate()); }}>This month</button>
        <button type="button" className="rounded-md border border-border px-2 py-1 hover:bg-muted" onClick={() => { setStartDate(dayjs().subtract(1, 'month').startOf('month').format(DATE_FORMAT)); setEndDate(dayjs().subtract(1, 'month').endOf('month').format(DATE_FORMAT)); }}>Last month</button>
        <button type="button" className="rounded-md border border-border px-2 py-1 hover:bg-muted" onClick={() => { setStartDate(dayjs().subtract(29, 'day').format(DATE_FORMAT)); setEndDate(defaultEndDate()); }}>Last 30 days</button>
        <button type="button" className="rounded-md border border-border px-2 py-1 hover:bg-muted" onClick={() => { setStartDate(dayjs().subtract(MAX_WINDOW_DAYS - 1, 'day').format(DATE_FORMAT)); setEndDate(defaultEndDate()); }}>
          Last
          {' '}
          {MAX_WINDOW_DAYS}
          {' '}
          days
        </button>
        <span className={`ml-auto tabular-nums ${windowError ? 'text-destructive' : 'text-muted-foreground'}`}>
          {windowError || `${windowDays} ${windowDays === 1 ? 'day' : 'days'}`}
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-3 border-t border-border pt-4">
        {canRun ? (
          <button
            type="button"
            className="inline-flex h-9 items-center rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50"
            disabled={regenState === 'running' || Boolean(windowError)}
            onClick={() => { void applyTimeline(); }}
          >
            {regenState === 'running' ? 'Regenerating…' : 'Apply & regenerate'}
          </button>
        ) : (
          <span className="text-xs text-muted-foreground">Viewers can inspect quality data but cannot regenerate it.</span>
        )}
        {regenState === 'ok' && (
          <span className="text-xs text-success">Regenerated. Reload the page to see the new window.</span>
        )}
        {regenState === 'error' && (
          <span className="text-xs text-destructive">{regenError || 'Regenerate failed'}</span>
        )}
      </div>
      {savedArgs.start_date && savedArgs.end_date && (
        <p className="text-xs text-muted-foreground">
          Last run used
          {' '}
          <span className="font-mono tabular-nums text-foreground">{String(savedArgs.start_date).slice(0, 10)}</span>
          {' → '}
          <span className="font-mono tabular-nums text-foreground">{String(savedArgs.end_date).slice(0, 10)}</span>
          {savedArgs.interval ? ` · ${savedArgs.interval === 'hours:1' ? 'hourly' : 'daily'}` : ''}
        </p>
      )}
    </div>
  );

  const renderSamplesInformation = () => (
    <div className="max-w-2xl space-y-4">
      <div>
        <h3 className="text-sm font-semibold">Table samples</h3>
        <p className="mt-1 text-sm text-muted-foreground">
          Sample rows from monitored tables, shown on the Sample tab of each table.
          When switched off, stored samples are removed and nobody can see them,
          including AI agents connected through the MCP hub.
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-3 border-t border-border pt-4">
        {samplesEnabled === null ? (
          <span className="text-xs text-muted-foreground">Loading…</span>
        ) : canEditSchedule ? (
          <>
            <button
              type="button"
              role="switch"
              aria-checked={samplesEnabled}
              aria-label="Table samples"
              disabled={samplesState === 'saving'}
              onClick={() => { void saveSamples(!samplesEnabled); }}
              className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 ${samplesEnabled ? 'bg-primary' : 'bg-muted-foreground/30'}`}
            >
              <span className={`inline-block h-5 w-5 rounded-full bg-background shadow transition-transform ${samplesEnabled ? 'translate-x-[22px]' : 'translate-x-0.5'}`} />
            </button>
            <span className="text-sm">{samplesEnabled ? 'Enabled' : 'Disabled'}</span>
            {samplesEnabled && (
              <span className="text-xs text-muted-foreground">Samples appear after the next run.</span>
            )}
          </>
        ) : (
          <span className="text-sm text-muted-foreground">
            {samplesEnabled ? 'Enabled' : 'Disabled by Administrator'}
          </span>
        )}
        {samplesState === 'error' && (
          <span className="text-xs text-destructive">{samplesError || 'Could not save'}</span>
        )}
      </div>
    </div>
  );

  const toggleActiveView = useCallback(
    (view: activeViewTypes) => {
      setActiveView(view);
    },
    [],
  );

  const view = {
    monitored: renderF2dqInformation(),
    dbt: renderDBTInformation(),
    timeline: renderTimelineInformation(),
    samples: renderSamplesInformation(),
  };

  return (
    <div>
      <section className="min-h-full w-full">
        <h2 className="mb-4 text-lg font-semibold tracking-tight">Settings</h2>
        <div className="flex gap-1 justify-between h-inherit">
          <aside className="settings-sidebar w-24 shrink-0">
            <ul className="my-4">
              <li
                className={`text-sm font-medium py-2 pl-0 mb-2 w-max cursor-pointer ${
                  activeView === 'monitored' ? 'active' : ''
                }`}
                onClick={toggleActiveView.bind(null, 'monitored')}
                role="presentation"
              >
                Tables
              </li>
              <li
                className={`text-sm font-medium py-2 pl-0 mb-2 w-max cursor-pointer ${
                  activeView === 'dbt' ? 'active' : ''
                }`}
                onClick={toggleActiveView.bind(null, 'dbt')}
                role="presentation"
              >
                Vars
              </li>
              <li
                className={`text-sm font-medium py-2 pl-0 mb-2 w-max cursor-pointer ${
                  activeView === 'timeline' ? 'active' : ''
                }`}
                onClick={toggleActiveView.bind(null, 'timeline')}
                role="presentation"
              >
                Timeline
              </li>
              <li
                className={`text-sm font-medium py-2 pl-0 mb-2 w-max cursor-pointer ${
                  activeView === 'samples' ? 'active' : ''
                }`}
                onClick={toggleActiveView.bind(null, 'samples')}
                role="presentation"
              >
                Samples
              </li>
            </ul>
          </aside>
          <div className="min-w-0 flex-1 rounded-lg border border-border bg-card p-4 [overflow-wrap:anywhere]">
            <div className="accordion px-2 mb-20">
              {view[activeView]}
            </div>
          </div>
        </div>
      </section>
    </div>
  );
};

export default Settings;
