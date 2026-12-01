import React, { ReactNode } from 'react';
import SyntaxHighlighter from 'react-syntax-highlighter';
import { dark } from 'react-syntax-highlighter/dist/esm/styles/hljs';

type CodeFormatterProps = {
    code: ReactNode
    language: string
    mode?: 'light' | 'dark';
  }

const CodeFormatter = ({ code, language, mode = 'dark' }: CodeFormatterProps): JSX.Element => (
  // The upstream accepted ``ReactNode`` for ``code``; the modern
  // ``react-syntax-highlighter`` typings only accept ``string``. The
  // SPA callers (Tables / Tests / Macros partials) always pass a
  // string, so we cast through ``string`` to keep the fork honest.
  <SyntaxHighlighter language={language} style={mode === 'dark' ? dark : undefined}>
    {code as string}
  </SyntaxHighlighter>
);

export default CodeFormatter;
