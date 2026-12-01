/**
 * No-op ``reportWebVitals``.
 *
 * The original SPA's entry used ``web-vitals`` for
 * performance telemetry. The control-plane is private; we never
 * phone home, so the function is a no-op. We keep the
 * default-export shape so the rest of the SPA can still
 * import it (``import reportWebVitals from './reportWebVitals';``).
 */
const reportWebVitals = (): void => {
  /* intentionally empty — f2dq does not collect client-side RUM */
};

export default reportWebVitals;
