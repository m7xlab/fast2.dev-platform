import dayjs from 'dayjs';
import React, {
  ReactElement, useContext, useMemo, useState,
} from 'react';
import { FaRegSmileWink } from 'react-icons/fa';
import utc from 'dayjs/plugin/utc';
import { EmptyContent, Table } from '../components';
import { CellProps, ColumnsProps } from '../components/Table';
import {
  OverviewData,
  F2dqOverviewContext,
  TestData,
} from '../contexts/f2dqOverviewContext';
import colors from '../utils/colors.js';
import { stripQuotes } from '../utils/helpers';
import ModelCell from './ModelCell';
import StatusCell from './StatusCell';

export interface TP {
  showRunAt: boolean;
  showModel: boolean;
  modelName?: string | null;
  showFilter?: boolean;
  showSearch?: boolean;
}

export type RightComponentProps = {
  options: string[];
  value: string;
  handleChange: (event: React.ChangeEvent<HTMLSelectElement>) => void;
  showOptionLabel?: boolean;
};

dayjs.extend(utc);

const TestNameCell = ({ value }: CellProps) => {
  const overview: OverviewData = useContext(F2dqOverviewContext);
  const { testNameMapping } = overview;
  const testName = testNameMapping[value?.toLowerCase()] || value;

  // No ``/tests/:name/:runAt`` route in the control-plane mount; show
  // the display name as plain text rather than a broken Link.
  return (
    <span className="text-sm font-semibold inline-flex flex-col">
      {testName}
    </span>
  );
};

export const RightComponent = ({
  options,
  value,
  handleChange,
  showOptionLabel = true,
}: RightComponentProps): JSX.Element => (
  <select
    className="px-2 py-1 rounded-md w-1/4 right-component border border-border"
    onChange={handleChange}
    value={value}
  >
    {showOptionLabel && (
      <option value="">All dates (new firsts)</option>
    )}
    {options.map((option: string) => (
      <option key={option} value={option}>
        {option}
      </option>
    ))}
  </select>
);

type generateTestsDataProps = {
  tests: TestData[];
  modelName?: string | null;
};

/**
 * QA fix — the model-scoped view must use the SAME lookup as the full
 * Tests page: filter the complete ``tests`` list by model and keep ALL
 * runs (every date). The previous implementation pulled rows out of
 * ``runAts`` (a record keyed by run time) via ``Object.keys(...).pop()``
 * and compared ``test.table_name === modelName`` verbatim, so the
 * Tables → Tests tab showed "No test for '<model>'" for every model but
 * the last key. Identifiers are normalised (quotes stripped, lowercased)
 * on both sides so relation names match model names.
 */
const generateTestsData = (props: generateTestsDataProps) => {
  const { tests, modelName } = props;
  const result: Array<TestData> = [];
  const runDates = new Set<string>();

  const wanted = modelName ? stripQuotes(modelName)?.toLowerCase() : null;
  for (let index = 0; index < tests.length; index++) {
    const test = tests[index];
    const model = stripQuotes(test.table_name)?.toLowerCase();
    if (wanted && model !== wanted) continue;
    runDates.add(test.run_at.slice(0, 10));

    result.push({ ...test });
  }

  return { result: result.sort((a, b) => dayjs(b.run_at).diff(a.run_at)), runDates };
};

function TestsPartial(params: TP): ReactElement {
  const {
    showModel,
    showFilter = true,
    showRunAt,
    modelName = null,
    showSearch = true,
  } = params;
  const overview: OverviewData = useContext(F2dqOverviewContext);
  const { tests } = overview;
  const [backUpData, setBackUpData] = useState([]);
  const [data, setData] = useState([]);
  const [options, setOptions] = useState([]);
  const [selectedOption, setSelectedOption] = useState('');

  const columns = useMemo(() => {
    const cols: ColumnsProps[] = [
      {
        Header: 'Test Name',
        accessor: 'test_name',
        Cell: TestNameCell,
      },
      {
        Header: 'Column',
        accessor: 'column_name',
      },
      {
        Header: 'Status',
        accessor: 'status',
        Cell: StatusCell,
      },
    ];
    if (showModel) {
      cols.splice(1, 0, {
        Header: 'Model',
        accessor: 'table_name',
        Cell: ModelCell,
        type: 'test',
      });
    }
    if (showRunAt) {
      cols.push({
        Header: 'Run At',
        accessor: 'run_at',
      });
    }

    return cols;
  }, [showModel, showModel]);

  const handleChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const option = e.target.value;
    setSelectedOption(option);
    if (option) {
      // ``option`` is a ``YYYY-MM-DD`` date; ``run_at`` is
      // ``YYYY-MM-DD HH:mm:ss`` — match on the date prefix so a day's
      // runs stay together regardless of their run times.
      setData(backUpData.filter((row: TestData) => row.run_at.startsWith(option)));
    } else {
      setData(backUpData);
    }
  };

  useMemo(() => {
    const { result, runDates } = generateTestsData({
      tests,
      modelName,
    });

    setOptions(Array.from(runDates).sort((a, b) => dayjs(b).diff(a)) as []);
    setBackUpData(result as []);
    setData(result as []);
  }, [tests, modelName]);

  const check = !showFilter
    ? null
    : () => (
      <RightComponent
        options={options}
        value={selectedOption}
        handleChange={handleChange}
      />
    );

  return (
    <>
      {data.length ? (
        <Table
          columns={columns}
          data={data}
          showSearch={showSearch}
          RightComponent={check}
        />
      ) : (
        <EmptyContent
          text={modelName ? `No test for '${modelName}' model` : 'No Test'}
        >
          <FaRegSmileWink size={80} color={colors.primary} />
        </EmptyContent>
      )}
    </>
  );
}

export default TestsPartial;
