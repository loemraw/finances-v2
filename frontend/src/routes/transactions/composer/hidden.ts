import type { Hidden, HiddenPart } from '$lib/ui';

/**
 * The id that the app keeps a transaction by. It's a tag in a comment of its header, so it's part
 * of the text, but it says nothing to a person and isn't theirs to change.
 */
export function hideId(id: string): Hidden {
	return {
		find: (text) => findId(text, id),
		attach: (line) => {
			const comment = /;\s*(?<said>.*)$/.exec(line)?.groups?.said;
			const before = comment === undefined ? '  ; ' : comment.trim() ? ', ' : '';
			return `${before}id:${id}`;
		}
	};
}

/** The text as someone sees it. */
export function withoutId(text: string, id: string): string {
	const part = findId(text, id);
	return part ? text.slice(0, part.from) + text.slice(part.to) : text;
}

function findId(text: string, id: string): HiddenPart | null {
	let start = 0;
	for (const [index, line] of text.split('\n').entries()) {
		// The comments of the transaction itself come before its accounts.
		if (index > 0 && !/^\s+;/.test(line)) {
			return null;
		}
		const found = findInLine(line, id);
		if (found) {
			const isAlone = index > 0 && found.from === 0;
			// A line with nothing else goes as a whole, with the break before it.
			return { ...found, from: start + found.from - (isAlone ? 1 : 0), to: start + found.to };
		}
		start += line.length + 1;
	}
	return null;
}

/** With what divides it from the rest. One that something was added to isn't its own any more. */
function findInLine(line: string, id: string): HiddenPart | null {
	const comment = line.indexOf(';');
	const tag = `id:${id}`;
	const at = comment < 0 ? -1 : line.indexOf(tag, comment);
	const [divider] = /^(?:\s*,\s*|\s*$)/.exec(line.slice(at + tag.length)) ?? [];
	if (at < 0 || divider === undefined || !/[;,\s]/.test(line.charAt(at - 1))) {
		return null;
	}
	const to = at + tag.length + divider.length;
	if (to < line.length) {
		return { from: at, to, isLast: false };
	}
	const said = line.slice(comment + 1, at).trimEnd();
	const before = said.trim() ? comment + 1 + said.replace(/[\s,;]+$/, '').length : comment;
	return { from: line.slice(0, before).trimEnd().length, to, isLast: true };
}
