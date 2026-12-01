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

import { describe, expect, test } from 'vitest'
import {
  connectorName,
  pipelineOf,
  ratios,
  splitTable,
  tableRows,
  totals,
  transformSteps
} from '@/components/operator-panel/parse'
import { formatBytes, formatCompact, formatCount } from '@/utils/format'

const SOURCE = {
  vertexId: 1,
  type: 'source',
  vertexName: 'pipeline-1 [Source[0]-Postgres-CDC]',
  tablePaths: ['shop.public.orders', 'shop.public.customers'],
  'TableSourceReceivedCount.shop.public.orders': '1200',
  'TableSourceReceivedQPS.shop.public.orders': '4.5',
  'TableSourceReceivedBytes.shop.public.orders': '2048',
  'TableSourceReceivedBytesPerSeconds.shop.public.orders': '100',
  'TableSourceReceivedCount.shop.public.customers': '30',
  'observability.sourceReadRatio': 0.4,
  'observability.sourceIdleRatio': 1.7
}

describe('operator names', () => {
  test('connector and pipeline come out of the vertex name', () => {
    expect(connectorName('pipeline-1 [Source[0]-Postgres-CDC]')).toBe('Postgres-CDC')
    expect(connectorName('pipeline-1 [Sink[0]-BigQuery-MultiTableSink]')).toBe('BigQuery-MultiTableSink')
    expect(pipelineOf('pipeline-12 [Sink[0]-Console]')).toBe('pipeline-12')
  })

  test('a transform chain lists its steps in order', () => {
    const name = 'pipeline-1 [TransformChain[Transform[0]-FilterRowKind->Transform[1]-RowKindExtractor]]'
    expect(transformSteps(name)).toEqual(['FilterRowKind', 'RowKindExtractor'])
    expect(connectorName(name)).toBe('FilterRowKind → RowKindExtractor')
    expect(transformSteps('pipeline-1 [Transform[0]-Field-Mapper]')).toEqual(['Field-Mapper'])
  })
})

describe('per-table metrics', () => {
  test('one row per table with totals across tables', () => {
    const rows = tableRows(SOURCE, 'source')
    expect(rows.map((r) => [r.namespace, r.name, r.rows])).toEqual([
      ['shop.public', 'orders', 1200],
      ['shop.public', 'customers', 30]
    ])
    expect(totals(rows)).toMatchObject({ rows: 1230, rowsPerSecond: 4.5, bytes: 2048, tables: 2, activeTables: 1 })
    expect(tableRows(SOURCE, 'transform')).toEqual([])
    expect(splitTable('orders')).toEqual({ namespace: '', name: 'orders' })
  })

  test('ratios are clamped to 0..1', () => {
    expect(ratios(SOURCE)).toEqual([
      { key: 'sourceReadRatio', value: 0.4 },
      { key: 'sourceIdleRatio', value: 1 }
    ])
  })
})

describe('number formatting', () => {
  test('counts, compact numbers and bytes stay short and readable', () => {
    expect(formatCount(3267518)).toBe('3,267,518')
    expect(formatCount(55.956)).toBe('55.96')
    expect(formatCompact(3267518)).toBe('3.3M')
    expect(formatBytes(4274012)).toBe('4.1 MB')
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes('x')).toBe('–')
  })
})
