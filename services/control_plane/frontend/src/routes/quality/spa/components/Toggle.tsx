import React from 'react';

type ToggleProps = {
    onChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
    label1: string;
    label2: string;
}

function Toggle({ onChange, label1, label2 }: ToggleProps): JSX.Element {
  return (
    <div className="flex items-center justify-center w-full">
      <label htmlFor="toggleB" className="flex items-center cursor-pointer">
        <div className="mr-2 whitespace-nowrap text-xs font-medium text-muted-foreground">{label1}</div>
        <div className="relative">
          <input
            type="checkbox"
            id="toggleB"
            className="sr-only sd"
            onChange={onChange}
          />
          <div className="block bg-muted w-10 h-6 rounded-full" />
          <div className="dot absolute left-1 top-1 bg-primary w-4 h-4 rounded-full transition" />
        </div>
        <div className="ml-2 whitespace-nowrap text-xs font-medium text-muted-foreground">{label2}</div>
      </label>
    </div>
  );
}

export default Toggle;
