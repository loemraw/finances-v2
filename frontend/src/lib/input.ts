/** Reading what people type: amounts as exact decimal strings, and dates as moments. */

export type Side = 'own' | 'owe';

export const NUMBER_MESSAGE = 'Enter a number, like 1,850.75';
const MINUS_MESSAGE = 'Leave out the minus sign and choose “I owe it” instead';

const PLAIN = /^(?:\d+(?:\.\d+)?|\.\d+)$/;
const GROUPED = /^[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?$/;

/** The number without a sign, in the backend's form ("1,850.50" is "1850.5"), or null. */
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

/** What is wrong with a typed quantity, if anything. */
export function amountProblem(text: string): string | undefined {
	const typed = text.trim();
	if (!typed) {
		return 'Enter an amount';
	}
	if (parseAmount(typed) !== null) {
		return undefined;
	}
	return /^[-\u2212]/.test(typed) && parseAmount(typed.slice(1)) !== null
		? MINUS_MESSAGE
		: NUMBER_MESSAGE;
}

/** Something owed is a negative quantity. */
export function withSide(amount: string, side: Side): string {
	return side === 'owe' && amount !== '0' ? `-${amount}` : amount;
}

export function withoutSign(amount: string): string {
	return amount.replace(/^-/, '');
}

/** The day of a moment in the browser's time zone, as a date field holds it. */
export function dayOf(moment: Date | string): string {
	const date = new Date(moment);
	const year = String(date.getFullYear()).padStart(4, '0');
	const month = String(date.getMonth() + 1).padStart(2, '0');
	const day = String(date.getDate()).padStart(2, '0');
	return `${year}-${month}-${day}`;
}

/** Whether a date field holds a real day that is not in the future. */
export function isPastOrToday(day: string): boolean {
	return /^\d{4}-\d{2}-\d{2}$/.test(day) && day <= dayOf(new Date());
}

/**
 * The moment to record a figure at. Today leaves it to the backend, which uses now. An earlier
 * day is noon, or the moment of the current figure if that is later the same day, so that the
 * new figure replaces it.
 */
export function momentFor(day: string, currentAsOf: string | null): string | undefined {
	if (day === dayOf(new Date())) {
		return undefined;
	}
	const noon = new Date(`${day}T12:00:00`);
	if (currentAsOf && dayOf(currentAsOf) === day && Date.parse(currentAsOf) > noon.getTime()) {
		return currentAsOf;
	}
	return noon.toISOString().replace('.000Z', 'Z');
}
