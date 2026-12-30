import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './index.css';
import './testpilot.css';
import './shell.css';
import './records.css';
import './board.css';
import './finding.css';
import './code.css';
import './login.css';
import { Tooltip } from './Tooltip';
import App from './App';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
    <Tooltip />
  </StrictMode>
);
