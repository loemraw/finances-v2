import '@testing-library/jest-dom/vitest';

// Node 25 exposes a stub localStorage object without Storage methods when
// --localstorage-file is unset, which can mask jsdom's Storage implementation.
if (
	typeof window !== 'undefined' &&
	(typeof window.localStorage?.getItem !== 'function' ||
		typeof window.localStorage?.setItem !== 'function' ||
		typeof window.localStorage?.clear !== 'function')
) {
	const store = new Map<string, string>();
	const memoryStorage: Storage = {
		get length() {
			return store.size;
		},
		clear() {
			store.clear();
		},
		getItem(key: string) {
			return store.get(key) ?? null;
		},
		key(index: number) {
			return Array.from(store.keys())[index] ?? null;
		},
		removeItem(key: string) {
			store.delete(key);
		},
		setItem(key: string, value: string) {
			store.set(key, String(value));
		}
	};
	Object.defineProperty(window, 'localStorage', {
		value: memoryStorage,
		configurable: true,
		writable: true
	});
	Object.defineProperty(globalThis, 'localStorage', {
		value: memoryStorage,
		configurable: true,
		writable: true
	});
}

// jsdom does not fully implement HTMLDialogElement.showModal / close.
if (typeof HTMLDialogElement !== 'undefined') {
	if (!HTMLDialogElement.prototype.showModal) {
		HTMLDialogElement.prototype.showModal = function showModal() {
			this.setAttribute('open', '');
		};
	}
	if (!HTMLDialogElement.prototype.close) {
		HTMLDialogElement.prototype.close = function close() {
			this.removeAttribute('open');
			this.dispatchEvent(new Event('close'));
		};
	}
}

// jsdom has no layout, so it can't say where text is. The text editor asks for that.
if (typeof Range !== 'undefined' && !Range.prototype.getClientRects) {
	Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
	Range.prototype.getBoundingClientRect = () => ({ x: 0, y: 0, width: 0, height: 0 }) as DOMRect;
}
