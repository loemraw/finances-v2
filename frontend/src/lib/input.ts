/** Reading what people type: amounts as exact decimal strings, and days. */

export const NUMBER_MESSAGE = 'Enter a number, like 1,850.75';

const PLAIN = /^(?:\d+(?:\.\d+)?|\.\d+)$/;
const GROUPED = /^[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?$/;

/** A number that can't have a sign, in the backend's form ("1,850.50" is "1850.5"), or null. */
export function parseAmount(text: string): string | null {
	const typed = text.trim();
	if (!PLAIN.test(typed) && !GROUPED.test(typed)) {
		return null;
	}
	const [whole = '', fraction = ''] = typed.replaceAll(',', '').split('.');
	const digits = whole.replace(/^0+(?=\d)/, '') || '0';
	const decimals = fraction.replace(/0+$/, '');
	return decimals ? `${digits}.${decimals}` : digits;
}

/** The same for a quantity, which can start with a minus sign: something owed is negative. */
export function parseQuantity(text: string): string | null {
	const [, sign, digits = ''] = /^([-\u2212]?)(\S*)$/.exec(text.trim()) ?? [];
	const amount = parseAmount(digits);
	return sign && amount !== null && amount !== '0' ? `-${amount}` : amount;
}

/** What is wrong with a typed quantity, if anything. */
export function quantityProblem(text: string): string | undefined {
	if (!text.trim()) {
		return 'Enter an amount';
	}
	return parseQuantity(text) === null ? NUMBER_MESSAGE : undefined;
}

/** The day of a moment in the browser's time zone, as a date field holds it. */
export function dayOf(moment: Date | string): string {
	const date = new Date(moment);
	const year = String(date.getFullYear()).padStart(4, '0');
	const month = String(date.getMonth() + 1).padStart(2, '0');
	const day = String(date.getDate()).padStart(2, '0');
	return `${year}-${month}-${day}`;
}

/** Today, in the browser's time zone. */
export function today(): string {
	return dayOf(new Date());
}

/** Whether a date field holds a real day that is not in the future. */
export function isPastOrToday(day: string): boolean {
	return /^\d{4}-\d{2}-\d{2}$/.test(day) && day <= today();
}
