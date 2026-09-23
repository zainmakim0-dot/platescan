// Cameras (stub): replaced by the camera grid in a later task.
import { setTitle } from '../app.js';
import { emptyState } from '../ui.js';

export function mount(root, params) {
  setTitle('Cameras');
  root.append(emptyState({
    icon: 'camera',
    title: 'No cameras yet',
    body: 'Add a USB webcam, an IP camera’s RTSP address, or a video file to watch it continuously.',
  }));
  return () => {};
}
