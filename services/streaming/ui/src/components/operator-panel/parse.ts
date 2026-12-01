/*
 * Licensed to the Apache Software Foundation (ASF) under one or more
 * contributor license agreements.  See the NOTICE file distributed with
 * this work for additional information regarding copyright ownership.
 * The ASF licenses this file to You under the Apache License, Version 2.0
 * (the "License"); you may not use this file except in compliance with
 * the License.  You may obtain a copy of the License at
 *
 *    http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

export type OperatorType = 'source' | 'transform' | 'sink'

export interface TableRow {
  table: string
  namespace: string
  name: string
  rows: number
  rowsPerSecond: number
  bytes: number
  bytesPerSecond: number
}

export interface Totals {
  rows: number
  rowsPerSecond: number
  bytes: number
  bytesPerSecond: number
  tables: number
  activeTables: number
}

const TABLE_METRICS: Record<'source' | 'sink', Record<'rows' | 'rowsPerSecond' | 'bytes' | 'bytesPerSecond', string>> = {
  source: {
    rows: 'TableSourceReceivedCount',
    rowsPerSecond: 'TableSourceReceivedQPS',
    bytes: 'TableSourceReceivedBytes',
    bytesPerSecond: 'TableSourceReceivedBytesPerSeconds'
  },
  sink: {
    rows: 'TableSinkWriteCount',
    rowsPerSecond: 'TableSinkWriteQPS',
    bytes: 'TableSinkWriteBytes',
    bytesPerSecond: 'TableSinkWriteBytesPerSeconds'
  }
}

const num = (value: unknown): number => {
  const n = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(n) ? n : 0
}

/** "pipeline-1 [Source[0]-Postgres-CDC]" → "pipeline-1" */
export const pipelineOf = (vertexName?: string): string =>
  vertexName?.match(/^\s*(pipeline-\d+)/)?.[1] ?? ''

const body = (vertexName?: string): string => {
  if (!vertexName) return ''
  const start = vertexName.indexOf('[')
  if (start < 0) return vertexName.trim()
  const inner = vertexName.slice(start + 1)
  return inner.endsWith(']') ? inner.slice(0, -1) : inner
}

/** Transform names from "TransformChain[Transform[0]-A->Transform[1]-B]" → ["A", "B"]. */
export const transformSteps = (vertexName?: string): string[] => {
  const steps = [...body(vertexName).matchAll(/Transform\[\d+\]-([^\]>-][^\]>]*?)(?=->|\]|$)/g)].map((m) => m[1])
  return steps.filter(Boolean)
}

/** "Postgres-CDC" for a source, "BigQuery-MultiTableSink" for a sink, "A → B" for a transform chain. */
export const connectorName = (vertexName?: string): string => {
  const inner = body(vertexName)
  const steps = transformSteps(vertexName)
  if (steps.length) return steps.join(' → ')
  const match = inner.match(/^(?:Source|Sink|Transform)\[\d+\]-(.+)$/)
  return (match?.[1] ?? inner).trim()
}

/** "db.schema.table" → { namespace: "db.schema", name: "table" } */
export const splitTable = (path: string): { namespace: string; name: string } => {
  const at = path.lastIndexOf('.')
  return at < 0 ? { namespace: '', name: path } : { namespace: path.slice(0, at), name: path.slice(at + 1) }
}

export const tableRows = (data: Record<string, unknown>, type?: string): TableRow[] => {
  if (type !== 'source' && type !== 'sink') return []
  const metrics = TABLE_METRICS[type]
  const paths = Array.isArray(data.tablePaths) ? (data.tablePaths as string[]) : []
  return paths.map((table) => ({
    table,
    ...splitTable(table),
    rows: num(data[`${metrics.rows}.${table}`]),
    rowsPerSecond: num(data[`${metrics.rowsPerSecond}.${table}`]),
    bytes: num(data[`${metrics.bytes}.${table}`]),
    bytesPerSecond: num(data[`${metrics.bytesPerSecond}.${table}`])
  }))
}

export const totals = (rows: TableRow[]): Totals =>
  rows.reduce<Totals>(
    (acc, row) => ({
      rows: acc.rows + row.rows,
      rowsPerSecond: acc.rowsPerSecond + row.rowsPerSecond,
      bytes: acc.bytes + row.bytes,
      bytesPerSecond: acc.bytesPerSecond + row.bytesPerSecond,
      tables: acc.tables + 1,
      activeTables: acc.activeTables + (row.rowsPerSecond > 0 ? 1 : 0)
    }),
    { rows: 0, rowsPerSecond: 0, bytes: 0, bytesPerSecond: 0, tables: 0, activeTables: 0 }
  )

/** Ratio metrics (0..1) under "observability.*" with the part after the prefix. */
export const ratios = (data: Record<string, unknown>): { key: string; value: number }[] =>
  Object.entries(data)
    .filter(([key, value]) => key.startsWith('observability.') && key.endsWith('Ratio') && value !== undefined)
    .map(([key, value]) => ({ key: key.slice('observability.'.length), value: Math.min(Math.max(num(value), 0), 1) }))

export const observed = (data: Record<string, unknown>, key: string): number | undefined => {
  const value = data[`observability.${key}`]
  return value === undefined ? undefined : num(value)
}

/** Flush signal totals for this operator ("FlushSignalTotal.Source[0]" → "FlushSignalTotal"). */
export const flushSignals = (data: Record<string, unknown>): { key: string; value: number }[] =>
  Object.entries(data)
    .filter(([key]) => key.startsWith('FlushSignal'))
    .map(([key, value]) => ({ key: key.split('.')[0], value: num(value) }))
