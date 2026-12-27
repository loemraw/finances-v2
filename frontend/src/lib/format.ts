/** Text for amounts and dates. Amounts are exact decimal strings and never become floats. */

const MINUS = '\u2212';
const LOCALE = 'en-US';

const knownCurrencies = new Set(Intl.supportedValuesOf('currency'));

function group(digits: string): string {
	return digits.replace(/\B(?=(\d{3})+$)/g, ',');
}

/** How many decimals amounts in a currency usually have. Undefined if it isn't one. */
function currencyDecimals(code: string | null): number | undefined {
	return code !== null && knownCurrencies.has(code)
		? new Intl.NumberFormat(LOCALE, { style: 'currency', currency: code }).resolvedOptions()
				.maximumFractionDigits
		: undefined;
}

/** Money rounded to the currency's own number of decimals, or to `decimals` if that is more. */
function roundMoney(amount: string, code: string | null, decimals = 0): string {
	const currency = currencyDecimals(code);
	const own = currency ?? 2;
	const format = new Intl.NumberFormat(LOCALE, {
		...(currency !== undefined && code !== null ? { style: 'currency', currency: code } : {}),
		minimumFractionDigits: own,
		maximumFractionDigits: Math.max(own, decimals),
		signDisplay: 'negative'
	});
	const text = format.format(amount as Intl.StringNumericLiteral).replace('-', MINUS);
	return currency !== undefined || code === null ? text : `${text} ${code}`;
}

/** Money in the currency's own format, rounded half away from zero. */
export function formatMoney(amount: string, code: string | null): string {
	return roundMoney(amount, code);
}

/** The same for what something changed by, so a gain has a plus sign. */
export function formatGain(amount: string, code: string | null): string {
	return `${!amount.startsWith('-') && isVisible(amount, code) ? '+' : ''}${formatMoney(amount, code)}`;
}

/** Whether it's at least the smallest amount that money in this currency is shown with. */
export function isVisible(amount: string, code: string | null): boolean {
	const [whole = '', fraction = ''] = amount.split('.');
	return /[1-9]/.test(whole + fraction.slice(0, currencyDecimals(code) ?? 2));
}

/** Like formatMoney, but below 1 with up to four significant digits, so it never reads as zero. */
export function formatPrice(amount: string, code: string | null): string {
	const zeros = /^-?0?\.(0*)[1-9]/.exec(amount)?.[1];
	return roundMoney(amount, code, zeros === undefined ? 0 : zeros.length + 4);
}

/**
 * How much there is of an asset, with every digit it has. A currency has at least its usual
 * decimals: 13.80 USD, but 310 VTI.
 */
export function formatQuantity(amount: string, asset: string | null = null): string {
	const negative = amount.startsWith('-');
	const [whole = '', given = ''] = (negative ? amount.slice(1) : amount).split('.');
	const fraction = given.padEnd(currencyDecimals(asset) ?? 0, '0');
	return `${negative ? MINUS : ''}${group(whole)}${fraction ? `.${fraction}` : ''}`;
}

/** What something changed by: money in its currency's own format, anything else as a quantity. */
export function formatChange(quantity: string, asset: string, decimals = 0): string {
	// Intl supports at most 100 places. A longer fraction still fits the exact quantity format.
	return knownCurrencies.has(asset) && decimals <= 100
		? roundMoney(quantity, asset, decimals)
		: `${formatQuantity(quantity, asset)} ${asset}`;
}

/** A moment in the browser's time zone. A day without a time is the same day everywhere. */
function readDate(text: string): Date {
	return new Date(/^\d{4}-\d{2}-\d{2}$/.test(text) ? `${text}T00:00:00` : text);
}

/** "Dec 24, 2026", in the browser's time zone. */
export function formatDate(moment: string): string {
	return readDate(moment).toLocaleDateString(LOCALE, {
		month: 'short',
		day: 'numeric',
		year: 'numeric'
	});
}

/** "Dec 24" this year and "Dec 24, 2025" otherwise. */
export function formatRecentDate(moment: string): string {
	const date = readDate(moment);
	return date.getFullYear() === new Date().getFullYear()
		? date.toLocaleDateString(LOCALE, { month: 'short', day: 'numeric' })
		: formatDate(moment);
}

/** "December 2026", from "2026-12". */
export function formatMonth(month: string): string {
	return readDate(`${month}-01`).toLocaleDateString(LOCALE, { month: 'long', year: 'numeric' });
}

/** "December", from "2026-12". */
export function formatMonthName(month: string): string {
	return readDate(`${month}-01`).toLocaleDateString(LOCALE, { month: 'long' });
}

/** "Dec 24, 2026, 3:05 PM", in the browser's time zone. */
export function formatMoment(moment: string): string {
	return new Date(moment).toLocaleString(LOCALE, { dateStyle: 'medium', timeStyle: 'short' });
}

/** "3:05 PM", in the browser's time zone. */
export function formatTime(moment: string): string {
	return new Date(moment).toLocaleTimeString(LOCALE, { timeStyle: 'short' });
}

/** "today, 3:05 PM", also for tomorrow and yesterday, and otherwise "Dec 20, 3:05 PM". */
export function formatWhen(moment: string): string {
	const date = new Date(moment);
	const day = new Date();
	day.setDate(day.getDate() + 1);
	for (const name of ['tomorrow', 'today', 'yesterday']) {
		if (date.toDateString() === day.toDateString()) {
			return `${name}, ${formatTime(moment)}`;
		}
		day.setDate(day.getDate() - 1);
	}
	return `${formatRecentDate(moment)}, ${formatTime(moment)}`;
}

/** "A", "A and B", or "A, B, and C". */
export function formatList(items: string[]): string {
	return new Intl.ListFormat(LOCALE).format(items);
}
