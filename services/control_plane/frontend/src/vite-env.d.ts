/// <reference types="vite/client" />

// Vite-specific module suffix. ``?worker`` returns a constructor for
// a Web Worker.
declare module "*?worker" {
  const ctor: new () => Worker;
  export default ctor;
}
