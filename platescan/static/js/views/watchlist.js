// Watchlist (stub): replaced by rules and alert history in a later task.
import { setTitle } from '../app.js';
import { emptyState } from '../ui.js';

export function mount(root, params) {
  setTitle('Watchlist');
  root.append(emptyState({
    icon: 'watch',
    title: 'No plates watched',
    body: 'Add a plate, or a pattern like AXJL*, to hear about it the moment it is read.',
  }));
  return () => {};
}
