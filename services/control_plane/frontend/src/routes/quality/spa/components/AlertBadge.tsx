import React, { PropsWithChildren, ReactElement } from 'react';

interface AlertBadgeProps {
  label: string;
}

const AlertBadge: React.FC<AlertBadgeProps> = (
  props: PropsWithChildren<AlertBadgeProps>,
): ReactElement => {
  const { label } = props;
  let classNames = 'badge rounded-full px-4 pt-1 pb-1.5 text-center object-right-top text-primary-foreground text-xs w-80 mr-3';
  if (label === 'anomalies' || label === 'anomaly') {
    classNames += ' bg-graph-anomaly';
  } else if (label === 'schema') {
    classNames += ' bg-graph-schema-change';
  } else if (label === 'test') {
    classNames += ' bg-graph-failed-test';
  } else {
    classNames += ' bg-muted text-muted-foreground';
  }
  return (
    <div className={classNames}>
      {label?.split('_')?.join(' ')}
    </div>
  );
};

export default AlertBadge;
