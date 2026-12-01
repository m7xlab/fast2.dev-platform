import React, { ReactElement } from 'react';
import { CheckCircle2, Minus, Plus, RefreshCw } from 'lucide-react';
import { generateSchemaChangeMessage } from '../utils/helpers';
import { F2dqModelDetails } from '../contexts/f2dqOverviewContext';

export interface SchemaChangesProps {
  modelDetails: F2dqModelDetails;
  showTitle?: boolean;
}

const OP_STYLE: Record<string, { icon: typeof Plus; cls: string; label: string }> = {
  column_added: { icon: Plus, cls: 'bg-success/15 text-success', label: 'Column added' },
  column_removed: { icon: Minus, cls: 'bg-destructive/15 text-destructive', label: 'Column removed' },
  type_change: { icon: RefreshCw, cls: 'bg-warning/15 text-warning', label: 'Type changed' },
};

function SchemaChanges(params: SchemaChangesProps): ReactElement {
  const { modelDetails, showTitle = true } = params;
  const changes = [...modelDetails.schemaChanges].sort(
    (a, b) => String(b.detected_time ?? '').localeCompare(String(a.detected_time ?? '')),
  );

  return (
    <div className="min-w-0 self-start overflow-hidden rounded-lg border border-border bg-card">
      <div className="flex items-center justify-between border-b border-border bg-muted/40 px-4 py-2.5">
        <span className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
          {showTitle ? 'Schema changes' : 'Changes'}
        </span>
        <span className="text-xs tabular-nums text-muted-foreground">{changes.length}</span>
      </div>
      {changes.length ? (
        <ul className="divide-y divide-border">
          {changes.map((change) => {
            const style = OP_STYLE[change.operation] ?? OP_STYLE.type_change;
            const Icon = style.icon;
            return (
              <li key={`${change.id}_${change.column_name}_${change.detected_time}`} className="flex items-start gap-3 px-4 py-3">
                <span className={`mt-0.5 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full ${style.cls}`}>
                  <Icon className="h-3.5 w-3.5" />
                </span>
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium">{style.label}</p>
                  <p className="break-words text-sm text-muted-foreground">{generateSchemaChangeMessage(change)}</p>
                </div>
              </li>
            );
          })}
        </ul>
      ) : (
        <div className="flex items-center gap-2 px-4 py-6 text-sm text-muted-foreground">
          <CheckCircle2 className="h-4 w-4 text-success" />
          No schema changes detected.
        </div>
      )}
    </div>
  );
}

export default SchemaChanges;
