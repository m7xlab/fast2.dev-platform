import React from 'react';
import { Link } from 'react-router-dom';
import { CellProps } from '../components/Table';
import { useF2dqProject } from '../F2dqProjectContext';

const ModelCell = ({ value, row, column }: CellProps): JSX.Element => {
  const { name } = useF2dqProject();
  const val = value?.split('.');
  const other = val?.splice(0, val?.length - 1)?.join('.');

  const table = val?.pop();
  // Outer SPA page is ``tab=lineage``; inner model-detail tab is ``section``.
  const section = row?.values?.type?.toLowerCase() || column?.type || 'anomaly';
  const model = encodeURIComponent(value?.toLowerCase() ?? '');
  const to = `/f2dq/${encodeURIComponent(name)}?tab=lineage&model=${model}&section=${encodeURIComponent(section)}`;

  return (
    <Link
      to={to}
      className="inline-flex flex-col text-primary"
    >
      <span className="text-base font-semibold">{table}</span>
      <em className="text-xs">{other}</em>
    </Link>
  );
};

export default ModelCell;
