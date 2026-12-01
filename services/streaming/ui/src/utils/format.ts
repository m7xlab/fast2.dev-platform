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

export function formatPercentFromRatio(ratio: unknown, digits = 2): string {
  const value =
    typeof ratio === 'number'
      ? ratio
      : ratio === null || ratio === undefined
        ? Number.NaN
        : Number(ratio)

  if (!Number.isFinite(value)) {
    return ''
  }

  const percent = value * 100
  if (percent !== 0 && Math.abs(percent) < 0.01) {
    return '<0.01%'
  }

  const formatted = percent.toFixed(digits).replace(/\.?0+$/, '')
  return `${formatted}%`
}

const toNumber = (value: unknown): number =>
  typeof value === 'number' ? value : value === null || value === undefined || value === '' ? Number.NaN : Number(value)

export function formatCount(value: unknown): string {
  const n = toNumber(value)
  if (!Number.isFinite(n)) return '–'
  return new Intl.NumberFormat('en-US', { maximumFractionDigits: Math.abs(n) < 100 ? 2 : 0 }).format(n)
}

export function formatCompact(value: unknown): string {
  const n = toNumber(value)
  if (!Number.isFinite(n)) return '–'
  return new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 }).format(n)
}

export function formatBytes(value: unknown): string {
  const n = toNumber(value)
  if (!Number.isFinite(n)) return '–'
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
  let size = Math.abs(n)
  let unit = 0
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024
    unit += 1
  }
  const text = unit === 0 ? String(Math.round(size)) : size.toFixed(size >= 100 ? 0 : 1)
  return `${n < 0 ? '-' : ''}${text} ${units[unit]}`
}
