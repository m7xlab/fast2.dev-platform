import React, { useMemo, ReactElement } from 'react';
import { ITableSchema } from '../contexts/f2dqOverviewContext';
import Table, { ColumnsProps } from './Table';

export interface TableSchemaProps {
  tableSchemas: ITableSchema[];
  showTitle?: boolean;
}

function TableSchema(params: TableSchemaProps): ReactElement {
  const { tableSchemas, showTitle } = params;
  const data = tableSchemas as unknown as Record<string, unknown>[];

  const columns: ColumnsProps[] = useMemo(() => [
    {
      Header: 'Column Name',
      accessor: 'column_name',
    },
    {
      Header: 'Data Type',
      accessor: 'data_type',
    },
  ],
  []);
  return (
    <>
      {showTitle && (
        <span className="text-lg">Table Schema</span>
      )}
      <div className="min-w-0 overflow-x-auto rounded-lg border border-border">
        <Table columns={columns} data={data} showSearch={false} />
      </div>
    </>
  );
}

export default TableSchema;
