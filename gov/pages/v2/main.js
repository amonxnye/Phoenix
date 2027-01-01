// Phoenix 2.0 — pick a view: ?view=atrium (default) or ?view=office.
import { start } from './ui.js';
const view = new URLSearchParams(location.search).get('view') === 'office' ? 'office' : 'atrium';
if (view === 'office') { const { createOffice } = await import('./office.js'); start(createOffice); }
else { const { createAtrium } = await import('./atrium.js'); start(createAtrium); }
import('./clients.js');                              // your own clients (private, token-gated)
