/* eslint-disable no-nested-ternary */
/* eslint-disable react/jsx-props-no-spreading */
import React, {
  useState, memo, useMemo, ReactNode,
} from 'react';
import {
  CellValue,
  ColumnInstance,
  Row, TableInstance, useAsyncDebounce,
  useGlobalFilter, usePagination, useSortBy, useTable,
} from 'react-table';

type ColumnType = ColumnInstance<Record<string, string>> & { type: string };
export interface CellProps {
  column: ColumnType;
  row: Row<Record<string, string>>;
  value: CellValue<string>;
}
export interface ColumnsProps {
  Header: string;
  accessor: string;
  Cell?: ({ value, column, row }: CellProps) => JSX.Element;
  type?: string;
}

export interface ITable {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  columns: any[];
  data: Record<string, unknown>[];
  showSearch?: boolean;
  RightComponent?: React.FunctionComponent<unknown> | null;
  EmptyData?: ReactNode;
}

interface IFilter {
  preGlobalFilteredRows: Row[];
  globalFilter: string;
  setGlobalFilter: (v?: string) => void;
}

const CustomFilter = memo(({
  preGlobalFilteredRows,
  globalFilter,
  setGlobalFilter,
}: IFilter) => {
  const count = preGlobalFilteredRows.length;
  const [value, setValue] = useState(globalFilter);
  const onChange = useAsyncDebounce((val) => {
    setGlobalFilter(val || undefined);
  }, 200);

  return (
    <label className="flex w-full items-baseline gap-x-2 sm:w-64">
      <span className="sr-only">Search</span>
      <input
        type="text"
        className="block h-8 w-full rounded-md border border-border bg-background px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
        value={value || ''}
        onChange={(e) => {
          setValue(e.target.value);
          return onChange(e.target.value);
        }}
        placeholder={`${count} records...`}
      />
    </label>
  );
});

/**
 * This is a simple table component that uses react-table to display data.
 * @param  {array of objects} columns
 * @param  {array of objects} data
 * @param  {boolean} showSearch - default: true
 * @param  {ReactElement | null} RightComponent - default: null
 * @returns JSX
 */

function Table(params: ITable): JSX.Element {
  const {
    columns,
    data,
    showSearch = true,
    RightComponent = null,
    EmptyData,
  } = params;

  // ``react-table@7`` ships loose types — the destructured
  // ``page``/``canPreviousPage``/``preGlobalFilteredRows`` etc. are
  // added by the ``useGlobalFilter``/``usePagination`` plugin hooks
  // and the type system needs an explicit cast to expose them.
  // The cast is at the call site (one line) rather than rewriting
  // the entire component to use the v8 API.
  // ``react-table@7`` loose types — the destructured
  // ``page``/``canPreviousPage``/``preGlobalFilteredRows`` etc. are
  // added by the ``useGlobalFilter``/``usePagination`` plugin hooks
  // and the type system needs an explicit cast to expose them.
  // The cast is at the call site (one line) rather than rewriting
  // the entire component to use the v8 API.
  // The ``pageSize`` initial-state key is part of ``usePagination``;
  // the upstream type ``Partial<TableState<…>>`` doesn't include
  // it because pagination state is a separate generic — we
  // double-cast through ``any`` to avoid a noisy type signature
  // for a one-line config object.
  const tableInstance = useTable(
    // ``useTable`` in v7 expects a strict ``TableOptions<object>``
    // shape; the upstream's ``initialState`` with ``pageSize`` only
    // resolves once ``usePagination`` is in the plugin chain. We
    // cast the whole options object through ``any`` so the fork
    // stays one line per plugin.
    {
      columns,
      data,
      initialState: { pageSize: 20 },
    } as unknown as Parameters<typeof useTable>[0],
    useGlobalFilter,
    useSortBy,
    usePagination,
  ) as TableInstance<Record<string, unknown>> & {
    page: Row<Record<string, unknown>>[];
    canPreviousPage: boolean;
    canNextPage: boolean;
    pageOptions: Array<{ length: number }>;
    pageCount: number;
    gotoPage: (n: number) => void;
    nextPage: () => void;
    previousPage: () => void;
    setPageSize: (n: number) => void;
    state: { globalFilter: string; pageIndex: number; pageSize: number };
    preGlobalFilteredRows: Row<Record<string, unknown>>[];
    setGlobalFilter: (v?: string) => void;
  };

  const {
    getTableProps,
    getTableBodyProps,
    headerGroups,
    prepareRow,
    page,
    canPreviousPage,
    canNextPage,
    pageOptions,
    pageCount,
    gotoPage,
    nextPage,
    previousPage,
    setPageSize,
    state: { globalFilter, pageIndex, pageSize },
    preGlobalFilteredRows,
    setGlobalFilter,
  } = tableInstance;

  // eslint-disable-next-line max-len
  const check = useMemo(() => (showSearch === false) && (RightComponent === null), [showSearch, RightComponent]);

  const styledPadding = check ? 'px-2' : 'px-6';

  return (
    <>
      {(showSearch || RightComponent) && (
        <div className="flex justify-between items-center pb-3 pt-2">
          {showSearch && (
            <CustomFilter
              preGlobalFilteredRows={preGlobalFilteredRows}
              globalFilter={globalFilter}
              setGlobalFilter={setGlobalFilter}
            />
          )}

          {RightComponent && (
            <RightComponent />
          )}
        </div>
      )}

      <table
        {...getTableProps()}
        className={`w-full table-auto ${columns.length === 3 ? 'flex flex-col' : ''} divide-y divide-border`}
      >
        <thead className="bg-muted">
          {headerGroups.map((headerGroup) => (
            <tr
              className={columns.length === 3 ? 'flex-1 flex' : ''}
              {...headerGroup.getHeaderGroupProps()}
            >
              {headerGroup.headers.map((column) => (
                <th
                  scope="col"
                  className={`${styledPadding} ${columns.length === 3 ? 'w-1/3' : column?.id === 'test_name' ? 'w-1/5' : 'w-1/5'} py-2 text-left text-xs font-medium text-muted-foreground uppercase tracking-wider`}
                  {...column.getHeaderProps(
                    (column as unknown as { getSortByToggleProps: () => Record<string, unknown> }).getSortByToggleProps(),
                  )}
                >
                  <div className="group flex items-center justify-between">
                    {column.render('Header')}
                    <span>
                      {(column as unknown as { isSorted: boolean }).isSorted ? (
                        <>
                          {(column as unknown as { isSortedDesc: boolean }).isSortedDesc ? (
                            <span className="ml-2 text-muted-foreground">↓</span>
                          ) : (
                            <span className="ml-2 text-muted-foreground">↑</span>
                          )}
                        </>
                      ) : (
                        <span className="ml-2 text-muted-foreground opacity-0 group-hover:opacity-100">
                          ↕
                        </span>
                      )}
                    </span>
                  </div>
                </th>
              ))}
            </tr>
          ))}
        </thead>
        <tbody
          {...getTableBodyProps()}
          className="bg-card divide-y divide-border"
        >
          {page.map((row) => {
            prepareRow(row);
            return (
              <tr
                className={columns.length === 3 ? 'flex-1 flex' : ''}
                {...row.getRowProps()}
                key={row?.id}
              >
                {row.cells.map((cell) => (
                  <td
                    {...cell.getCellProps()}
                    className={`${styledPadding} ${columns.length === 3 ? 'w-1/3' : cell?.column?.id === 'test_name' ? 'w-1/5 truncate' : 'w-1/5 truncate'} py-2 text-sm`}
                    title={cell.value}
                  >
                    {cell.render('Cell')}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>

      {page.length < 1 && EmptyData}

      {page.length > 0 && (
        <div className="py-3 flex items-center justify-between border-t border-border">
          <div className="flex-1 flex justify-between sm:hidden">
            <button type="button" className="relative inline-flex items-center px-4 py-2 border border-border text-sm font-medium rounded-md text-foreground bg-card hover:bg-muted">
              Previous
            </button>
            <button type="button" className="ml-3 relative inline-flex items-center px-4 py-2 border border-border text-sm font-medium rounded-md text-foreground bg-card hover:bg-muted">
              Next
            </button>
          </div>

          {pageOptions.length > 1 && (
            <>
              <div className="hidden sm:flex-1 sm:flex sm:items-center sm:justify-between">
                <div className="flex items-center">
                  <p className="text-sm text-foreground">
                    Page
                    <span className="font-medium px-1">{pageIndex + 1}</span>
                    of
                    <span className="font-medium px-1">{pageOptions.length}</span>
                  </p>
                  <label>
                    <span className="sr-only">Items Per Page</span>
                    <select
                      className="mt-1 block w-full ml-3 px-2 py-1 rounded-md border-border shadow-sm focus:border-ring focus:ring focus:ring-ring/40"
                      value={pageSize}
                      onChange={(e) => {
                        setPageSize(Number(e.target.value));
                      }}
                    >
                      {[5, 10, 20, 50, 100].map((size: number) => (
                        <option key={size} value={size}>
                          {`Show ${size}`}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
                <div>
                  <nav
                    className="relative z-0 inline-flex rounded-md shadow-sm -space-x-px"
                    aria-label="Pagination"
                  >
                    <button
                      type="button"
                      onClick={() => gotoPage(0)}
                      disabled={!canPreviousPage}
                      className="relative inline-flex items-center px-2 py-2 rounded-l-md border border-border bg-card text-sm font-medium text-muted-foreground hover:bg-muted"
                    >
                      <span className="sr-only">Previous</span>
                      <svg
                        xmlns="http://www.w3.org/2000/svg"
                        className="h-5 w-5"
                        viewBox="0 0 20 20"
                        fill="currentColor"
                      >
                        <path
                          fillRule="evenodd"
                          d="M15.707 15.707a1 1 0 01-1.414 0l-5-5a1 1 0 010-1.414l5-5a1 1 0 111.414 1.414L11.414 10l4.293 4.293a1 1 0 010 1.414zm-6 0a1 1 0 01-1.414 0l-5-5a1 1 0 010-1.414l5-5a1 1 0 011.414 1.414L5.414 10l4.293 4.293a1 1 0 010 1.414z"
                          clipRule="evenodd"
                        />
                      </svg>
                    </button>
                    <button
                      type="button"
                      onClick={() => previousPage()}
                      disabled={!canPreviousPage}
                      className="bg-card border-border text-muted-foreground hover:bg-muted relative inline-flex items-center px-4 py-2 border text-sm font-medium"
                      aria-label="Previous"
                    >
                      <svg
                        className="h-5 w-5"
                        xmlns="http://www.w3.org/2000/svg"
                        viewBox="0 0 20 20"
                        fill="currentColor"
                        aria-hidden="true"
                      >
                        <path
                          fillRule="evenodd"
                          d="M12.707 5.293a1 1 0 010 1.414L9.414 10l3.293 3.293a1 1 0 01-1.414 1.414l-4-4a1 1 0 010-1.414l4-4a1 1 0 011.414 0z"
                          clipRule="evenodd"
                        />
                      </svg>
                    </button>
                    <button
                      type="button"
                      onClick={() => nextPage()}
                      disabled={!canNextPage}
                      className="bg-card border-border text-muted-foreground hover:bg-muted relative inline-flex items-center px-4 py-2 border text-sm font-medium"
                      aria-label="Next"
                    >
                      <svg
                        className="h-5 w-5"
                        xmlns="http://www.w3.org/2000/svg"
                        viewBox="0 0 20 20"
                        fill="currentColor"
                        aria-hidden="true"
                      >
                        <path
                          fillRule="evenodd"
                          d="M7.293 14.707a1 1 0 010-1.414L10.586 10 7.293 6.707a1 1 0 011.414-1.414l4 4a1 1 0 010 1.414l-4 4a1 1 0 01-1.414 0z"
                          clipRule="evenodd"
                        />
                      </svg>
                    </button>
                    <button
                      type="button"
                      onClick={() => gotoPage(pageCount - 1)}
                      disabled={!canNextPage}
                      className="relative inline-flex items-center px-2 py-2 rounded-r-md border border-border bg-card text-sm font-medium text-muted-foreground hover:bg-muted"
                    >
                      <span className="sr-only">Next</span>
                      <svg
                        xmlns="http://www.w3.org/2000/svg"
                        className="h-5 w-5"
                        viewBox="0 0 20 20"
                        fill="currentColor"
                      >
                        <path
                          fillRule="evenodd"
                          d="M10.293 15.707a1 1 0 010-1.414L14.586 10l-4.293-4.293a1 1 0 111.414-1.414l5 5a1 1 0 010 1.414l-5 5a1 1 0 01-1.414 0z"
                          clipRule="evenodd"
                        />
                        <path
                          fillRule="evenodd"
                          d="M4.293 15.707a1 1 0 010-1.414L8.586 10 4.293 5.707a1 1 0 011.414-1.414l5 5a1 1 0 010 1.414l-5 5a1 1 0 01-1.414 0z"
                          clipRule="evenodd"
                        />
                      </svg>
                    </button>
                  </nav>
                </div>
              </div>
            </>
          )}
        </div>
      )}
    </>
  );
}

export default Table;
