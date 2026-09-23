// Live (stub): replaced by the browser-webcam reader in a later task.
import { setTitle } from '../app.js';
import { emptyState } from '../ui.js';

export function mount(root, params) {
  setTitle('Live');
  root.append(emptyState({
    icon: 'live',
    title: 'The camera is off',
    body: 'Live reads plates from this computer’s camera while this page is open.',
  }));
  return () => {};
}
