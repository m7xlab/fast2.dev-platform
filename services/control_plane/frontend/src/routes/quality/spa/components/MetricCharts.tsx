import dayjs from 'dayjs';
import EChartsReactCore from 'echarts-for-react/lib/core';
import { LineSeriesOption, ScatterSeriesOption } from 'echarts/charts';
import {
  GridComponentOption,
  MarkAreaComponentOption,
  SingleAxisComponentOption,
  TitleComponentOption,
  TooltipComponentOption,
  VisualMapComponentOption,
} from 'echarts/components';
import * as echarts from 'echarts/core';
import React, { ReactElement, useEffect, useState } from 'react';
import { FaRegSmileBeam, FaRegSmileWink } from 'react-icons/fa';
import { useSearchParams } from 'react-router-dom';
import { Anomaly, Metric, F2dqModelDetails } from '../contexts/f2dqOverviewContext';
import {
  extractComponentFromIdentifier, generateAnomalyIdentifier,
  getFormatter,
  metricValue,
} from '../utils';
import { colors } from '../utils/colors';
import EmptyContent from './EmptyContent';

export interface MetricChartsProps {
  modelDetails: F2dqModelDetails;
  showAnomalies: boolean;
  showTitle?: boolean;
  fullWidth?: boolean;
}

interface VisualPiece {
  min?: number;
  max?: number;
  lt?: number;
  gt?: number;
  inRange?: Record<string, unknown>;
  color?: string[];
}

type ECOption = echarts.ComposeOption<| LineSeriesOption
  | TitleComponentOption
  | ScatterSeriesOption
  | MarkAreaComponentOption
  | VisualMapComponentOption
  | SingleAxisComponentOption
  | TooltipComponentOption
  | GridComponentOption>;

const compactNumber = (v: number): string => {
  const abs = Math.abs(v);
  const units: Array<[number, string]> = [[1e12, 'T'], [1e9, 'B'], [1e6, 'M'], [1e3, 'k']];
  for (const [n, u] of units) {
    if (abs >= n) return `${Number((v / n).toFixed(abs / n >= 100 ? 0 : 1))}${u}`;
  }
  return Number.isInteger(v) ? String(v) : String(Number(v.toFixed(2)));
};

const axisFormatter = (metricName: string) => {
  const template = getFormatter(metricName);
  return (value: number) => template.replace('{value}', compactNumber(value));
};

const formatTime = (timeWindowEnd: string, intervalLengthSec: number): string => {
  const xAxisTimestampFormat = 'YYYY-MM-DD HH:mm';
  const xAxisDateFormat = 'YYYY-MM-DD';
  if (intervalLengthSec < 86400) {
    return dayjs(timeWindowEnd).format(xAxisTimestampFormat);
  }
  return dayjs(timeWindowEnd).format(xAxisDateFormat);
};

const generateMarkAreas = (
  anomaliesMap: Map<string, Anomaly[]>,
  columnName: string,
  metricName: string): Array<{
    xAxis?: number | string;
    yAxis?: number | string;
    itemStyle?: { color: string };
  }> => {
  // ``arr`` accumulates ECharts ``MarkArea2DDataItemOption`` tuple
  // pairs (each push is ``[coord1, coord2]``). The TypeScript
  // signature is intentionally loose to mirror the upstream
  // original SPA behaviour; the real typing comes from
  // ``ECOption`` in the chart option builder.
  const arr: Array<unknown> = [];
  // '' empty string key contains anomalies for table level metrics.
  let anomalies: Array<Anomaly>;
  if (anomaliesMap.has(columnName)) {
    anomalies = anomaliesMap.get(columnName) as Array<Anomaly>;
  } else {
    anomalies = (anomaliesMap.has('') ? anomaliesMap.get('') : []) as Array<Anomaly>;
  }
  for (const anomaly of anomalies) {
    if (anomaly.metric === metricName) {
      const intervalLengthSec = Number(anomaly.interval_length_sec);
      const prevTimeWindowEnd = dayjs(anomaly.time_window_end)
        .subtract(intervalLengthSec, 's').format();
      const currTimeWindowEnd = anomaly.time_window_end;
      arr.push([
        {
          xAxis: formatTime(prevTimeWindowEnd, intervalLengthSec),
        },
        {
          xAxis: formatTime(currTimeWindowEnd, intervalLengthSec),
        },
      ]);
    }
  }
  return arr as Array<{
    xAxis?: number | string;
    yAxis?: number | string;
    itemStyle?: { color: string };
  }>;
};

const generatePiecesForVisualMap = (
  metrics: Array<Metric>, anomalies: Map<string, Anomaly[]>, columnName: string,
): VisualPiece[] => {
  const pieces: VisualPiece[] = [];
  const anomaliesTimeWindow = (anomalies.has(columnName)
    ? anomalies.get(columnName)
    : []) as Array<Anomaly>;
  const set = new Set(anomaliesTimeWindow.map((a) => `${a.metric}_${a.time_window_end}`));
  for (let i = 0; i < metrics.length; i++) {
    const metric = metrics[i];
    const key = `${metric.metric}_${metric.time_window_end}`;
    if (set.has(key)) {
      pieces.push({
        gt: i - 1,
        lte: i,
      } as VisualPiece);
    }
  }
  return pieces;
};

const generateMetricChartOption = (
  key: string, metrics: Metric[], anomaliesMap: Map<string, Anomaly[]>, isTableMetric: boolean,
): ECOption => {
  const metricName = extractComponentFromIdentifier(key, 'metricName');
  const columnName = extractComponentFromIdentifier(key, 'columnName');
  const title = isTableMetric
    ? `${extractComponentFromIdentifier(key, 'metricName')}`
    : `${extractComponentFromIdentifier(key, 'metricName')}(${extractComponentFromIdentifier(key, 'columnName')})`;
  const pieces = generatePiecesForVisualMap(metrics, anomaliesMap, columnName);
  return {
    backgroundColor: 'transparent',
    textStyle: {
      color: colors.foreground,
    },
    title: {
      text: title,
      left: 0,
      textStyle: {
        color: colors.foreground,
        fontSize: 13,
        fontWeight: 600,
      },
    },
    grid: {
      top: 40, right: 12, bottom: 4, left: 4, containLabel: true,
    },
    xAxis: {
      type: 'category',
      data: metrics.map((m) => formatTime(m.time_window_end, Number(m.interval_length_sec))),
      axisLabel: {
        color: colors.mutedForeground,
      },
      axisLine: {
        lineStyle: { color: colors.border },
      },
      splitLine: {
        lineStyle: { color: colors.border },
      },
    },
    yAxis: {
      type: 'value',
      axisLabel: {
        formatter: axisFormatter(metricName),
        color: colors.mutedForeground,
      },
      axisLine: {
        lineStyle: { color: colors.border },
      },
      splitLine: {
        lineStyle: { color: colors.border },
      },
    },
    series: [
      {
        name: title,
        data: metrics.map(metricValue),
        type: 'line',
        color: colors.chatLine,
        smooth: true,
        markArea: {
          itemStyle: {
            color: colors.markArea,
          },
          // The upstream's ``MarkArea1DDataItemOption`` is a tuple
          // of two coord objects, which the strict ECharts types
          // don't infer from the array builder. We cast through
          // ``unknown`` to keep the call site readable.
          data: generateMarkAreas(
            anomaliesMap,
            columnName,
            metricName,
          ) as unknown as never,
        },
      },
    ],
    tooltip: {
      trigger: 'axis',
      axisPointer: {
        type: 'line',
      },
      backgroundColor: colors.card,
      borderColor: colors.border,
      textStyle: {
        color: colors.foreground,
      },
    },
    visualMap: {
      show: false,
      dimension: 0,
      pieces: pieces as unknown as Array<Record<string, unknown>>,
      inRange: {
        // if no anomaly exists, everything is in range hence don't color red
        color: pieces.length ? colors.secondary : colors.chatLine,
      },
      outOfRange: {
        color: colors.chatLine,
      },
    },
  };
};

function useThemeKey(): string {
  const read = () => `${document.documentElement.getAttribute('data-theme') ?? ''}|${document.documentElement.className}`;
  const [key, setKey] = useState(read);
  useEffect(() => {
    const obs = new MutationObserver(() => setKey(read()));
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class', 'style'] });
    return () => obs.disconnect();
  }, []);
  return key;
}

function MetricCharts(params: MetricChartsProps): ReactElement {
  const themeKey = useThemeKey();
  const {
    modelDetails, showAnomalies,
    showTitle = true, fullWidth = true,
  } = params;
  const [searchParams] = useSearchParams();
  const model = searchParams.get('model') as string;
  const anomaliesMap = modelDetails.anomalies;
  const metricsObj = modelDetails.metrics;
  const anomaliesChartOptions: Array<[string, ECOption]> = [];
  const tableMetricChartsMap: Map<string, ECOption> = new Map<string, ECOption>();
  const columnMetricChartsMap: Map<string, ECOption> = new Map<string, ECOption>();
  metricsObj.tableMetrics.forEach((metrics, key) => {
    const option = generateMetricChartOption(key, metrics, anomaliesMap, true);
    tableMetricChartsMap.set(key, option);
  });
  metricsObj.columnMetrics.forEach((metrics, key) => {
    const option = generateMetricChartOption(key, metrics, anomaliesMap, false);
    columnMetricChartsMap.set(key, option);
  });
  const latestAnomalyByKey = new Map<string, string>();
  anomaliesMap.forEach((anomalies) => {
    for (const anomaly of anomalies) {
      const key = generateAnomalyIdentifier(model, anomaly);
      if (!tableMetricChartsMap.has(key) && !columnMetricChartsMap.has(key)) continue;
      const prev = latestAnomalyByKey.get(key);
      if (!prev || anomaly.time_window_end > prev) latestAnomalyByKey.set(key, anomaly.time_window_end);
    }
  });
  Array.from(latestAnomalyByKey.entries())
    .sort((a, b) => b[1].localeCompare(a[1]))
    .forEach(([key]) => {
      const val = (tableMetricChartsMap.get(key) ?? columnMetricChartsMap.get(key)) as ECOption;
      anomaliesChartOptions.push([key, { ...val }]);
    });
  const tableMetricCharts = Array.from(tableMetricChartsMap).map(([key, option]) => (
    <EChartsReactCore key={`${key}_${themeKey}`} echarts={echarts} option={option} style={{ height: 260 }} />
  ));
  const columnMetricCharts = Array.from(columnMetricChartsMap).map(([key, option]) => (
    <EChartsReactCore key={`${key}_${themeKey}`} echarts={echarts} option={option} style={{ height: 260 }} />
  ));

  const alertMetricCharts = anomaliesChartOptions.map(([key, option]) => (
    <EChartsReactCore key={`alert_${key}_${themeKey}`} echarts={echarts} option={option} style={{ height: 260 }} />
  ));

  return (
    <>
      {showAnomalies
        ? (
          <>
            <div
              className={`${(!fullWidth && alertMetricCharts.length) && 'grid grid-cols-1 gap-6 xl:grid-cols-2'} overflow-hidden sm:rounded-lg p-4 mt-3 mb-3`}
            >
              {alertMetricCharts.length ? alertMetricCharts : (
                <EmptyContent text="No Anomalies!">
                  <FaRegSmileBeam size={50} color={colors.primary} />
                </EmptyContent>
              )}
            </div>
          </>
        )
        : (
          <>
            {showTitle && (
              <span className="text-lg text-capitalize">Table Metrics</span>
            )}
            <div
              className={`${(!fullWidth && tableMetricCharts.length) && 'grid grid-cols-1 gap-6 xl:grid-cols-2'} overflow-hidden border-b border-border sm:rounded-lg p-4 mt-3 mb-3`}
            >
              {tableMetricCharts.length ? tableMetricCharts : (
                <EmptyContent text="Add this table to f2dq config to generate metrics">
                  <FaRegSmileWink size={50} color={colors.primary} />
                </EmptyContent>
              )}
            </div>
            {showTitle && (
              <span className="text-lg">Column Metrics</span>
            )}
            <div
              className={`${(!fullWidth && columnMetricCharts.length) && 'grid grid-cols-1 gap-6 xl:grid-cols-2'} overflow-hidden border-b border-border sm:rounded-lg p-4 mt-3 mb-3`}
            >
              {columnMetricCharts.length ? columnMetricCharts : (
                <EmptyContent text="Add this table to f2dq config to generate metrics">
                  <FaRegSmileWink size={50} color={colors.primary} />
                </EmptyContent>
              )}
            </div>
          </>
        )}
    </>
  );
}

export default MetricCharts;
