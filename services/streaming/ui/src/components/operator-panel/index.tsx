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

import {
  NCollapse,
  NCollapseItem,
  NDataTable,
  NInput,
  NProgress,
  type DataTableColumns
} from 'naive-ui'
import { computed, defineComponent, ref, type PropType, type VNodeChild } from 'vue'
import { useI18n } from 'vue-i18n'
import Configuration from '@/components/configuration'
import { formatBytes, formatCompact, formatCount, formatPercentFromRatio } from '@/utils/format'
import {
  connectorName,
  flushSignals,
  observed,
  pipelineOf,
  ratios,
  tableRows,
  totals,
  transformSteps,
  type TableRow
} from './parse'
import './index.scss'

type Data = Record<string, unknown>

export const TypeBadge = defineComponent({
  props: { type: { type: String, default: '' } },
  setup(props) {
    const { t } = useI18n()
    return () =>
      props.type ? (
        <span class={['op-badge', `op-badge--${props.type}`]}>
          {t(`detail.panel.type.${props.type}`)}
        </span>
      ) : null
  }
})

/** Drawer header: type, connector and where it sits in the job. */
export const OperatorHeader = defineComponent({
  props: {
    type: { type: String, default: '' },
    vertexName: { type: String, default: '' },
    vertexId: { type: [Number, String], default: '' }
  },
  setup(props) {
    const { t } = useI18n()
    return () => (
      <div class="op-header">
        <div class="op-header__title">
          <TypeBadge type={props.type} />
          <span class="op-header__name" title={props.vertexName}>
            {connectorName(props.vertexName)}
          </span>
        </div>
        <div class="op-header__meta">
          {[pipelineOf(props.vertexName), props.vertexId !== '' ? `${t('detail.panel.operator')} ${props.vertexId}` : '']
            .filter(Boolean)
            .join(' · ')}
        </div>
      </div>
    )
  }
})

export const EdgeHeader = defineComponent({
  props: {
    fromName: { type: String, default: '' },
    fromType: { type: String, default: '' },
    toName: { type: String, default: '' },
    toType: { type: String, default: '' }
  },
  setup(props) {
    return () => (
      <div class="op-header">
        <div class="op-header__title op-header__title--edge">
          <TypeBadge type={props.fromType} />
          <span class="op-header__name" title={props.fromName}>{connectorName(props.fromName)}</span>
          <span class="op-header__arrow">→</span>
          <TypeBadge type={props.toType} />
          <span class="op-header__name" title={props.toName}>{connectorName(props.toName)}</span>
        </div>
        <div class="op-header__meta">{pipelineOf(props.fromName)}</div>
      </div>
    )
  }
})

const Tile = (label: string, value: string, hint?: string): VNodeChild => (
  <div class="op-tile">
    <div class="op-tile__label">{label}</div>
    <div class="op-tile__value">{value}</div>
    {hint ? <div class="op-tile__hint">{hint}</div> : null}
  </div>
)

const Section = (title: string, content: VNodeChild, aside?: VNodeChild): VNodeChild => (
  <section class="op-section">
    <div class="op-section__head">
      <h4 class="op-section__title">{title}</h4>
      {aside}
    </div>
    {content}
  </section>
)

const RatioBars = (items: { key: string; value: number }[], label: (key: string) => string): VNodeChild => (
  <div class="op-ratios">
    {items.map((item) => (
      <div class="op-ratio" key={item.key}>
        <div class="op-ratio__row">
          <span>{label(item.key)}</span>
          <span class="op-num">{formatPercentFromRatio(item.value, 1)}</span>
        </div>
        <NProgress
          type="line"
          percentage={Math.round(item.value * 1000) / 10}
          showIndicator={false}
          height={6}
          borderRadius={3}
        />
      </div>
    ))}
  </div>
)

export const OperatorPanel = defineComponent({
  props: {
    data: { type: Object as PropType<Data>, default: () => ({}) }
  },
  setup(props, { slots }) {
    const { t, te } = useI18n()
    const search = ref('')
    const type = computed(() => String(props.data.type ?? ''))
    const rows = computed(() => tableRows(props.data, type.value))
    const sum = computed(() => totals(rows.value))
    const filtered = computed(() => {
      const q = search.value.trim().toLowerCase()
      return q ? rows.value.filter((r) => r.table.toLowerCase().includes(q)) : rows.value
    })
    const ratioLabel = (key: string) =>
      te(`detail.observability.${key}`) ? t(`detail.observability.${key}`) : key

    const columns = computed<DataTableColumns<TableRow>>(() => [
      {
        title: t('detail.panel.table'),
        key: 'table',
        sorter: (a, b) => a.table.localeCompare(b.table),
        render: (row) => (
          <div class="op-table-name" title={row.table}>
            <span class="op-table-name__name">{row.name}</span>
            {row.namespace ? <span class="op-table-name__ns">{row.namespace}</span> : null}
          </div>
        )
      },
      {
        title: t('detail.panel.rows'),
        key: 'rows',
        align: 'right',
        width: 110,
        sorter: (a, b) => a.rows - b.rows,
        defaultSortOrder: 'descend',
        render: (row) => <span class="op-num">{formatCount(row.rows)}</span>
      },
      {
        title: t('detail.panel.rowsPerSecond'),
        key: 'rowsPerSecond',
        align: 'right',
        width: 100,
        sorter: (a, b) => a.rowsPerSecond - b.rowsPerSecond,
        render: (row) => <span class="op-num">{formatCount(row.rowsPerSecond)}</span>
      },
      {
        title: t('detail.panel.data'),
        key: 'bytes',
        align: 'right',
        width: 100,
        sorter: (a, b) => a.bytes - b.bytes,
        render: (row) => <span class="op-num">{formatBytes(row.bytes)}</span>
      },
      {
        title: t('detail.panel.dataPerSecond'),
        key: 'bytesPerSecond',
        align: 'right',
        width: 100,
        sorter: (a, b) => a.bytesPerSecond - b.bytesPerSecond,
        render: (row) => <span class="op-num">{formatBytes(row.bytesPerSecond)}/s</span>
      }
    ])

    return () => {
      const d = props.data
      const s = sum.value
      const isTransform = type.value === 'transform'
      const steps = transformSteps(String(d.vertexName ?? ''))
      const flushes = flushSignals(d)
      const ms = isTransform ? observed(d, 'transformProcessMsPerRecord') : observed(d, 'sinkWriteMsPerRecord')
      const recordsIn = observed(d, isTransform ? 'transformRecordsIn' : 'sinkRecordsIn')
      const recordsOut = observed(d, 'transformRecordsOut')

      return (
        <div class="op-panel">
          {isTransform ? (
            <div class="op-tiles">
              {Tile(t('detail.observability.recordsIn'), recordsIn === undefined ? '–' : formatCompact(recordsIn))}
              {Tile(t('detail.observability.recordsOut'), recordsOut === undefined ? '–' : formatCompact(recordsOut))}
              {Tile(t('detail.observability.processMsPerRecord'), ms === undefined ? '–' : `${ms.toFixed(3)} ms`)}
            </div>
          ) : rows.value.length ? (
            <div class="op-tiles">
              {Tile(t('detail.panel.rows'), formatCompact(s.rows), t('detail.panel.acrossTables', { count: s.tables }))}
              {Tile(t('detail.panel.rowsPerSecond'), formatCount(s.rowsPerSecond),
                t('detail.panel.activeTables', { count: s.activeTables }))}
              {Tile(t('detail.panel.data'), formatBytes(s.bytes))}
              {Tile(t('detail.panel.dataPerSecond'), `${formatBytes(s.bytesPerSecond)}/s`)}
            </div>
          ) : null}

          {steps.length
            ? Section(
                t('detail.panel.steps'),
                <ol class="op-steps">
                  {steps.map((step, i) => (
                    <li key={i}>
                      <span class="op-steps__index">{i + 1}</span>
                      {step}
                    </li>
                  ))}
                </ol>
              )
            : null}

          {ratios(d).length ? Section(t('detail.panel.throughput'), RatioBars(ratios(d), ratioLabel)) : null}

          {rows.value.length
            ? Section(
                `${t('detail.panel.tables')} (${rows.value.length})`,
                <NDataTable
                  class="op-table"
                  size="small"
                  columns={columns.value}
                  data={filtered.value}
                  rowKey={(row: TableRow) => row.table}
                  maxHeight={420}
                  virtualScroll={filtered.value.length > 60}
                  pagination={false}
                  scrollX={560}
                />,
                <NInput
                  class="op-search"
                  size="small"
                  clearable
                  placeholder={t('detail.panel.searchTables')}
                  value={search.value}
                  onUpdateValue={(v: string) => (search.value = v)}
                />
              )
            : null}

          {slots.live ? Section(t('detail.panel.live'), slots.live()) : null}

          {flushes.length
            ? Section(
                t('detail.panel.flushSignals'),
                <div class="op-kv">
                  {flushes.map((f) => (
                    <div class="op-kv__row" key={f.key}>
                      <span>{f.key}</span>
                      <span class="op-num">{formatCount(f.value)}</span>
                    </div>
                  ))}
                </div>
              )
            : null}

          <NCollapse class="op-raw">
            <NCollapseItem title={t('detail.panel.allFields')} name="raw">
              <Configuration data={d}></Configuration>
            </NCollapseItem>
          </NCollapse>
        </div>
      )
    }
  }
})

export const EdgePanel = defineComponent({
  props: {
    data: { type: Object as PropType<Data>, default: () => ({}) }
  },
  setup(props, { slots }) {
    const { t } = useI18n()
    return () => {
      const d = props.data
      const size = Number(d['edge.queueSize'] ?? 0)
      const capacity = Number(d['edge.queueCapacity'] ?? 0)
      const blockedMs = Number(d['edge.emitBlockedNs'] ?? 0) / 1_000_000
      const items = [
        { key: 'bpRatio', value: Math.min(Math.max(Number(d['edge.bpRatio'] ?? 0), 0), 1) },
        { key: 'queueFillRatio', value: Math.min(Math.max(Number(d['edge.queueFillRatio'] ?? 0), 0), 1) }
      ]
      return (
        <div class="op-panel">
          <div class="op-tiles">
            {Tile(t('detail.observability.bpRatio'), formatPercentFromRatio(items[0].value, 1) || '0%')}
            {Tile(t('detail.observability.queueFillRatio'), formatPercentFromRatio(items[1].value, 1) || '0%')}
            {Tile(t('detail.panel.queue'), `${formatCount(size)} / ${formatCount(capacity)}`)}
            {Tile(t('detail.panel.emitBlocked'), `${formatCount(blockedMs)} ms`)}
          </div>
          {Section(t('detail.panel.throughput'), RatioBars(items, (key) => t(`detail.observability.${key}`)))}
          {slots.live ? Section(t('detail.panel.live'), slots.live()) : null}
          <NCollapse class="op-raw">
            <NCollapseItem title={t('detail.panel.allFields')} name="raw">
              <Configuration data={d}></Configuration>
            </NCollapseItem>
          </NCollapse>
        </div>
      )
    }
  }
})
