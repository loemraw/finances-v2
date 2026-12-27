/** Counting in days such as "2026-12-24", whatever the time zone. */

const DAY = 24 * 60 * 60 * 1000;

function write(moment: number): string {
	return new Date(moment).toISOString().slice(0, 10);
}

export function isDay(text: string): boolean {
	return (
		/^\d{4}-\d{2}-\d{2}$/.test(text) && !Number.isNaN(Date.parse(text)) && addDays(text, 0) === text
	);
}

/** The day so many days after another one, or before it. */
export function addDays(day: string, count: number): string {
	return write(Date.parse(day) + count * DAY);
}

/** How many days there are from one until another. */
export function daysBetween(from: string, to: string): number {
	return (Date.parse(to) - Date.parse(from)) / DAY;
}

/** The same day so many months before, or the last one if that month is shorter. */
export function monthsBefore(day: string, count: number): string {
	const [year = 0, month = 1, date = 1] = day.split('-').map(Number);
	const last = new Date(Date.UTC(year, month - count, 0)).getUTCDate();
	return write(Date.UTC(year, month - 1 - count, Math.min(date, last)));
}
