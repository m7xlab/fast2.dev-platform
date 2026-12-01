import React, { ReactElement, useMemo } from 'react';
import Select, {
  GroupBase,
  OptionProps,
  SingleValueProps,
  StylesConfig,
  components,
  FilterOptionOption,
} from 'react-select';

export interface optionsProps {
  value: string;
  label: string;
  /** Short table / model name for hierarchical display. */
  tableName?: string;
  /** ``database.schema`` (or schema) shown under the table name. */
  schemaLabel?: string;
}

export type SelectGroupedOption = GroupBase<optionsProps>;

export interface selectProps {
  value?: optionsProps | null;
  options: optionsProps[] | SelectGroupedOption[];
  placeholder: string;
  handleChange: (option: optionsProps | null) => void;
}

function HierarchicalOption(props: OptionProps<optionsProps, false>): ReactElement {
  const { data } = props;
  const primary = data.tableName || data.label;
  const secondary = data.schemaLabel;
  return (
    <components.Option {...props}>
      <div className="f2dq-select-option">
        <div className="f2dq-select-option__primary">{primary}</div>
        {secondary ? (
          <div className="f2dq-select-option__secondary" title={secondary}>
            {secondary}
          </div>
        ) : null}
      </div>
    </components.Option>
  );
}

function HierarchicalSingleValue(
  props: SingleValueProps<optionsProps, false>,
): ReactElement {
  const { data } = props;
  const primary = data.tableName || data.label;
  const secondary = data.schemaLabel;
  return (
    <components.SingleValue {...props}>
      <span className="f2dq-select-value">
        <span className="f2dq-select-value__primary">{primary}</span>
        {secondary ? (
          <span className="f2dq-select-value__secondary" title={secondary}>
            {secondary}
          </span>
        ) : null}
      </span>
    </components.SingleValue>
  );
}

function filterHierarchicalOption(
  option: FilterOptionOption<optionsProps>,
  rawInput: string,
): boolean {
  const q = rawInput.trim().toLowerCase();
  if (!q) return true;
  const { data } = option;
  return (
    data.value.toLowerCase().includes(q)
    || data.label.toLowerCase().includes(q)
    || (data.tableName?.toLowerCase().includes(q) ?? false)
    || (data.schemaLabel?.toLowerCase().includes(q) ?? false)
  );
}

function SelectInput(params: selectProps): ReactElement {
  const {
    options, placeholder, handleChange, value,
  } = params;

  const styles: StylesConfig<optionsProps, false> = useMemo(() => ({
    control: (base, state) => ({
      ...base,
      backgroundColor: 'var(--card)',
      borderColor: state.isFocused ? 'var(--ring)' : 'var(--border)',
      color: 'var(--foreground)',
      minHeight: 38,
      boxShadow: state.isFocused ? '0 0 0 1px var(--ring)' : 'none',
      '&:hover': { borderColor: 'var(--ring)' },
    }),
    valueContainer: (base) => ({
      ...base,
      flexWrap: 'nowrap',
      overflow: 'hidden',
    }),
    placeholder: (base) => ({
      ...base,
      color: 'var(--muted-foreground)',
      whiteSpace: 'nowrap',
      overflow: 'hidden',
      textOverflow: 'ellipsis',
      maxWidth: '100%',
    }),
    singleValue: (base) => ({
      ...base,
      color: 'var(--foreground)',
      maxWidth: '100%',
      overflow: 'hidden',
    }),
    input: (base) => ({
      ...base,
      color: 'var(--foreground)',
      margin: 0,
      padding: 0,
    }),
    menu: (base) => ({
      ...base,
      backgroundColor: 'var(--popover)',
      color: 'var(--popover-foreground)',
      border: '1px solid var(--border)',
      zIndex: 100,
      overflow: 'hidden',
    }),
    menuList: (base) => ({
      ...base,
      paddingTop: 0,
      paddingBottom: 4,
    }),
    groupHeading: (base) => ({
      ...base,
      color: 'var(--muted-foreground)',
      fontSize: '0.7rem',
      fontWeight: 600,
      textTransform: 'none',
      letterSpacing: '0.01em',
      padding: '8px 12px 4px',
      whiteSpace: 'nowrap',
      overflow: 'hidden',
      textOverflow: 'ellipsis',
    }),
    option: (base, state) => ({
      ...base,
      backgroundColor: state.isSelected
        ? 'var(--primary)'
        : state.isFocused
          ? 'var(--muted)'
          : 'transparent',
      color: state.isSelected
        ? 'var(--primary-foreground)'
        : 'var(--foreground)',
      cursor: 'pointer',
      paddingTop: 8,
      paddingBottom: 8,
    }),
    indicatorSeparator: (base) => ({
      ...base,
      backgroundColor: 'var(--border)',
    }),
    dropdownIndicator: (base) => ({
      ...base,
      color: 'var(--muted-foreground)',
      '&:hover': { color: 'var(--foreground)' },
    }),
    clearIndicator: (base) => ({
      ...base,
      color: 'var(--muted-foreground)',
      '&:hover': { color: 'var(--foreground)' },
    }),
  }), []);

  return (
    <Select<optionsProps, false, GroupBase<optionsProps>>
      options={options}
      isClearable
      isSearchable
      placeholder={placeholder}
      onChange={handleChange}
      value={value}
      styles={styles}
      filterOption={filterHierarchicalOption}
      components={{
        Option: HierarchicalOption,
        SingleValue: HierarchicalSingleValue,
      }}
      classNamePrefix="f2dq-select"
    />
  );
}

export default SelectInput;
