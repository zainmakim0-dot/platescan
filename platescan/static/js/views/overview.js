// Overview (stub): replaced by the dashboard in a later task.
import { setTitle } from '../app.js';
import { emptyState } from '../ui.js';

export function mount(root, params) {
  setTitle('Overview');
  root.append(emptyState({
    icon: 'overview',
    title: 'Nothing read yet',
    body: 'Start by scanning a photo or adding a camera.',
    action: [
      { label: 'Scan a photo', href: '/scan', kind: 'primary', icon: 'scan' },
      { label: 'Add a camera', href: '/cameras', icon: 'camera' },
    ],
  }));
  return () => {};
}
