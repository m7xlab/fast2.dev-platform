import React, {
  FC,
  ReactElement,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react';
import { FaRegClipboard } from 'react-icons/fa';
import { Link, useLocation, useSearchParams } from 'react-router-dom';
import { Select, Toggle } from '../components';
import {
  DbtMacro,
  OverviewData,
  F2dqOverviewContext,
  SelectOptionProps,
} from '../contexts/f2dqOverviewContext';
import { CodeFormatter } from '../partials';
import { copyToClipboard, PROJECT_NAME, spaLink } from '../utils';

const Macros: FC = (): ReactElement => {
  const overview: OverviewData = useContext(F2dqOverviewContext);

  const [, setURLSearchParams] = useSearchParams();
  const [searchParams] = useSearchParams();
  const { pathname } = useLocation();

  const {
    loading, macros, macrosOptions, macroModelUsedIn, macroDepends, metaData,
  } = overview;

  const PACKAGE_NAME = metaData?.project_dict?.name || '';
  const [macroDetails, setMacroDetails] = useState<DbtMacro>();
  const [optionValue, setOptionValue] = useState<SelectOptionProps | null>();

  const [monitored, setMonitored] = useState<boolean>(false);

  const macro = searchParams.get('macro') as string;

  useEffect(() => {
    if (macro && macros && !loading) {
      setOptionValue({
        value: macro,
        label: macro,
      });
      setMacroDetails(macros[macro] as DbtMacro);
    }
  }, [!loading, macro]);

  const handleChange = (option: SelectOptionProps | null) => {
    if (option && macros) {
      const mac = option.value as string;
      setOptionValue({
        value: mac,
        label: mac,
      });
      setMacroDetails(macros[mac] as DbtMacro);
      // Merge, don't replace: ``setURLSearchParams({ macro })``
      // dropped the outer ``?tab=macros`` that selected this page, so
      // choosing a macro bounced the user back to Alerts.
      setURLSearchParams((prev) => {
        const next = new URLSearchParams(prev);
        next.set('macro', mac);
        return next;
      });
    }
  };

  const options = useMemo(() => {
    if (monitored) {
      return macrosOptions.filter((option) => option.value.includes(PACKAGE_NAME));
    }

    return macrosOptions;
  }, [monitored, macros]);

  const macrosList = useMemo(() => {
    const list = Array.from(options.values()).map((option) => option.value);

    return new Set([...list]);
  }, [options]);

  const toggleMacro = useCallback(() => {
    setMonitored(!monitored);
  }, [monitored]);

  return (
    <>
      {loading ? (
        <p>Loading...</p>
      ) : (
        <>
          <section className="mb-6">
            <h1 className="text-lg font-semibold tracking-tight">Macros</h1>
            <p className="mb-3 text-sm text-muted-foreground">Macros used by the project and the quality package, with their SQL and usages.</p>
            <div className="flex flex-wrap items-center gap-4">
              <div className="w-full md:w-96">
                <Select
                  value={optionValue}
                  options={options}
                  handleChange={handleChange}
                  placeholder="Macro Name"
                />
              </div>
              <div>
                <Toggle
                  label1="Package macros"
                  label2="My macros"
                  onChange={toggleMacro}
                />
              </div>
            </div>
          </section>

          {!macroDetails && (
            <div className="overflow-hidden rounded-lg border border-border bg-card">
              <div className="border-b border-border px-4 py-2.5 text-sm font-medium">
                {options.length}
                {' '}
                macros
              </div>
              <ul className="grid max-h-[560px] grid-cols-1 overflow-y-auto md:grid-cols-2 xl:grid-cols-3">
                {options.map((o) => (
                  <li key={o.value} className="border-b border-border md:border-r">
                    <button
                      type="button"
                      onClick={() => handleChange(o)}
                      className="block w-full truncate px-4 py-2 text-left font-mono text-xs hover:bg-muted/40"
                      title={o.value}
                    >
                      {o.label}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {macroDetails?.macro_sql && (
            <section className="bg-card rounded-md px-3 pt-4 pb-10 mb-6">
              <ul className="flex justify-between items-center flex-wrap text-sm font-medium border-b border-border">
                <li>
                  <h4 className="font-bold text-xl">Code</h4>
                </li>

                <li className="flex-end">
                  <button
                    onClick={() => copyToClipboard(macroDetails.macro_sql)}
                    type="button"
                    className="inline-flex items-center p-4 rounded-t-lg text-black copy-icon font-semibold"
                  >
                    <FaRegClipboard size={16} className="mr-2 text-black " />
                    Copy to clipboard
                  </button>
                </li>
              </ul>

              <div className="mt-3">
                <div className="flex flex-col mt-2 rounded-md overflow-hidden">
                  <CodeFormatter
                    code={macroDetails.macro_sql.trim()}
                    language="sql"
                  />
                </div>
              </div>
            </section>
          )}

          {(Boolean(macroModelUsedIn?.[macro]?.length)
            || Boolean(macroDepends?.[macro]?.length)) && (
            <section className="bg-card rounded-md px-3 pt-4 pb-10 mb-6">
              <h4 className="font-bold text-xl">Used In</h4>
              {Boolean(macroModelUsedIn?.[macro]?.length) && (
                <div className="flex flex-col mt-2">
                  <p className="text-xs mb-1">Table</p>
                  <ul className="marker:text-primary space-y-3 text-muted-foreground">
                    {macroModelUsedIn?.[macro]?.map((table) => (
                      <li
                        className="text-sm mb-1 font-semibold text-primary"
                        key={table}
                      >
                        {table.includes(PROJECT_NAME) ? (
                          <>{table}</>
                        ) : (
                          <Link
                            to={spaLink(pathname, searchParams, {
                              tab: 'tables',
                              model: table,
                              section: 'anomalies',
                            })}
                          >
                            {table}
                          </Link>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {Boolean(macroDepends?.[macro]?.length) && (
                <div className="mt-3">
                  <div className="flex flex-col mt-4">
                    <p className="text-xs mb-1">Macro</p>
                    <ul className="marker:text-primary space-y-3 text-muted-foreground">
                      {macroDepends?.[macro]?.map((mac) => (
                        <li
                          className="text-sm mb-1 font-semibold text-primary"
                          key={mac}
                        >
                          {!macrosList.has(mac) ? (
                            <>{mac}</>
                          ) : (
                            <Link
                              to={spaLink(pathname, searchParams, {
                                tab: 'macros',
                                macro: mac,
                              })}
                            >
                              {mac}
                            </Link>
                          )}
                        </li>
                      ))}
                    </ul>
                  </div>
                </div>
              )}
            </section>
          )}

          {Boolean(macroDetails?.depends_on?.macros?.length) && (
            <section className="bg-card rounded-md px-3 pt-4 pb-10 mb-6">
              <h4 className="font-bold text-xl">Depends On</h4>
              <div className="mt-3">
                {Boolean(macroDetails?.depends_on?.macros?.length) && (
                  <div className="flex flex-col mt-4">
                    <p className="text-xs mb-1">Macro</p>
                    <ul className="marker:text-primary space-y-3 text-muted-foreground">
                      {macroDetails?.depends_on?.macros?.map((mac) => (
                        <li
                          className="text-sm mb-1 font-semibold text-primary"
                          key={mac}
                        >
                          {!macrosList.has(mac) ? (
                            <>{mac}</>
                          ) : (
                            <Link
                              to={spaLink(pathname, searchParams, {
                                tab: 'macros',
                                macro: mac,
                              })}
                            >
                              {mac}
                            </Link>
                          )}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            </section>
          )}
        </>
      )}
    </>
  );
};

export default Macros;
