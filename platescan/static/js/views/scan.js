// Scan (stub): replaced by photo, batch and video scanning in a later task.
import { setTitle } from '../app.js';
import { emptyState } from '../ui.js';

export function mount(root, params) {
  setTitle('Scan');
  root.append(emptyState({
    icon: 'upload',
    title: 'Drop photos or a video',
    body: 'Plates are read on this Mac. Photos are saved to your history with the plate crop; nothing leaves the computer.',
  }));
  return () => {};
}
