// Settings (stub): replaced by the grouped settings panels in a later task.
import { setTitle } from '../app.js';
import { emptyState } from '../ui.js';

export function mount(root, params) {
  setTitle('Settings');
  root.append(emptyState({
    icon: 'settings',
    title: 'Recognition, storage and alerts',
    body: 'Choose your home regions, how long history is kept, how alerts reach you, and which plates are on your list.',
  }));
  return () => {};
}
