// Plates (stub): replaced by the filtered sightings search in a later task.
import { setTitle } from '../app.js';
import { emptyState } from '../ui.js';

export function mount(root, params) {
  setTitle('Plates');
  const q = params.query.get('q');
  root.append(emptyState({
    icon: 'plates',
    title: q ? `No sightings match “${q}”` : 'Nothing read yet',
    body: 'Every plate you scan or a camera reads is kept here, searchable by plate or pattern.',
    action: [
      { label: 'Scan a photo', href: '/scan', kind: 'primary', icon: 'scan' },
      { label: 'Add camera', href: '/cameras', icon: 'camera' },
    ],
  }));
  return () => {};
}
