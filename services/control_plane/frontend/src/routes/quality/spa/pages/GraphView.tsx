import React, { ReactElement } from 'react';
import { GraphPartial } from '../partials';

const GraphView: React.FC = (): ReactElement => (
  <div className="h-full relative">
    <div className="mb-3">
      <h1 className="text-lg font-semibold tracking-tight">Lineage</h1>
      <p className="text-sm text-muted-foreground">Model dependencies with quality signals. Select a node for its metrics, tests and schema.</p>
    </div>

    <GraphPartial />
  </div>
);

export default GraphView;
