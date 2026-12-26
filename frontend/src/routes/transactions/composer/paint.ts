import type { Span } from '$lib/ui';

/**
 * Colors for the lines of a transaction. They only help to tell its parts apart: what the text
 * means is for hledger to say, in the labels.
 */

const HEADER = /^(?<date>\S+)(?<gap>\s*)(?<mark>[*!])?\s*(?<code>\([^)]*\))?/;
const POSTING = /^\s+(?<mark>[*!]\s*)?(?<account>[^\s;](?:\S| (?=\S))*)?/;

export function paintLine(line: string, number: number): Span[] {
	const spans: Span[] = [];
	const add = (part: string, from: number, text: string | undefined) => {
		const words = text?.trimEnd();
		if (words) {
			spans.push({ from, to: from + words.length, class: `ui-editor__${part}` });
		}
	};
	const addComment = (from: number) => add('comment', from, line.slice(from));

	const isHeader = number === 1 && /^\S/.test(line);
	const start = (isHeader ? HEADER : POSTING).exec(line);
	if (!start?.groups) {
		if (/^\s*;/.test(line)) {
			addComment(line.indexOf(';'));
		}
		return spans;
	}
	const comment = line.indexOf(';', start[0].length);
	const end = comment < 0 ? line.length : comment;
	const { date, gap = '', mark, code, account } = start.groups;
	if (isHeader) {
		add('date', 0, date);
		add('mark', (date + gap).length, mark);
		add('code', start[0].length - (code?.length ?? 0), code);
		const words = line.slice(start[0].length, end);
		const [payee = '', note] = splitAt(words, '|');
		add('payee', start[0].length + indentOf(payee), payee.trimStart());
		if (note !== undefined) {
			const from = start[0].length + payee.length + 1;
			add('note', from + indentOf(note), note.trimStart());
		}
	} else {
		add('mark', line.length - line.trimStart().length, mark);
		add('account', start[0].length - (account?.length ?? 0), account);
		const amount = line.slice(start[0].length, end);
		add('amount', start[0].length + indentOf(amount), amount.trimStart());
	}
	if (comment >= 0) {
		addComment(comment);
	}
	return spans;
}

const indentOf = (text: string) => text.length - text.trimStart().length;

function splitAt(text: string, mark: string): [string, string?] {
	const at = text.indexOf(mark);
	return at < 0 ? [text] : [text.slice(0, at), text.slice(at + 1)];
}
