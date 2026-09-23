// Plate detail (stub): replaced by the per-plate history in a later task.
import { setTitle } from '../app.js';
import { emptyState, h, plateChip } from '../ui.js';

export function mount(root, params) {
  const plate = params.plate || '';
  setTitle(plate);
  root.append(
    h('div', { style: { marginBottom: '24px' } }, plateChip({ display: plate, size: 'lg' })),
    emptyState({
      title: `No history for ${plate} yet`,
      body: 'Sightings of this plate, its list record and your notes are shown here.',
      action: { label: 'Search similar plates', href: `/plates?q=${encodeURIComponent(plate)}&lookalike=1`, icon: 'search' },
    }),
  );
  return () => {};
}
