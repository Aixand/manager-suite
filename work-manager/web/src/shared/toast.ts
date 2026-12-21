import { createToastQueue } from "../bbb/components/Toast/toastQueue";

/** Single application-wide queue; rendered once by <ToastRegion> in App. */
export const toastQueue = createToastQueue();

/** A message with an undo. The message closes as soon as the undo is used, so it cannot run twice. */
export function notifyWithUndo(title: string, undo: () => void) {
  const key = toastQueue.add(
    {
      title,
      action: {
        label: "Undo",
        onPress: () => {
          toastQueue.close(key);
          undo();
        },
      },
    },
    { timeout: 8000 },
  );
}

export function notify(title: string, description?: string) {
  toastQueue.add({ title, description }, { timeout: 4000 });
}
