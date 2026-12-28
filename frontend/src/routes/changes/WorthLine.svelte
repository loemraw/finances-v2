<script lang="ts">
	import { untrack } from 'svelte';
	import { scaleLinear } from 'd3-scale';
	import { line } from 'd3-shape';
	import { addDays, daysBetween } from '$lib/days';
	import { formatGain, formatMoney, formatRecentDate } from '$lib/format';
	import { changesAddress } from '$lib/navigation';
	import { Button, LoadProblem } from '$lib/ui';
	import { compareAmounts, loadDays, MOST_CHART_DAYS, moveWindow } from './chart';
	import { ONE_DAY, OTHER, rangeWords, signOf, type Dates, type Day, type Selection } from './data';

	interface Props extends Dates {
		name: string;
		main: string;
		of: string | null;
		today: string;
		view: Dates;
		onview: (dates: Dates) => void;
		onselect: (asked: Partial<Selection>, plotted: Dates) => void;
	}

	let { name, main, since, until, of, today, view, onview, onselect }: Props = $props();

	interface Request extends Dates {
		of: string | null;
	}
	interface Reading extends Request {
		days: Day[];
	}
	interface Point {
		index: number;
		date: string;
		amount: string | null;
		value: number | null;
		day: Day | undefined;
	}
	interface Gesture {
		id: number;
		start: number;
		canDrag: boolean;
	}

	const HEIGHT = 208;
	const TOP = 21;
	const BOTTOM = HEIGHT - 33;
	const TICKS = 4;
	const id = $props.id();

	let plot: SVGSVGElement | undefined = $state();
	let dateControl: HTMLDivElement | undefined = $state();
	let width = $state(0);
	let reading = $state.raw<Reading | null>(null);
	let failure = $state.raw<{ asked: Request; reason: string } | null>(null);
	let load: (() => Promise<void>) | null = null;

	let hover = $state<number | null>(null);
	let touched = $state<number | null>(null);
	let keyboard = $state<number | null>(null);
	let gesture = $state.raw<Gesture | null>(null);
	let wheel = 0;

	const target = $derived.by(() => ({ since: view.since, until: view.until, of }));
	const visible = $derived(reading?.of === of ? reading : null);
	const plotted = $derived(visible ?? target);
	const span = $derived(daysBetween(view.since, view.until));
	const plottedSpan = $derived(daysBetween(plotted.since, plotted.until));
	const isLoaded = $derived(Boolean(visible && sameWindow(visible, target)));
	const problem = $derived(failure?.asked === target ? failure.reason : null);
	const isLoading = $derived(!isLoaded && problem === null);

	$effect(() => {
		const asked = target;
		const ready = untrack(() => visible);
		if (ready && sameWindow(ready, asked)) {
			return;
		}
		const controller = new AbortController();
		cancelPointer();
		keyboard = null;
		touched = null;

		async function read() {
			const result = await loadDays(asked, asked.of, controller.signal);
			if (!controller.signal.aborted) {
				if ('value' in result) {
					reading = { ...asked, days: result.value };
					failure = null;
				} else {
					failure = { asked, reason: result.reason };
				}
			}
		}

		load = read;
		void read();
		return () => controller.abort();
	});

	$effect(() => {
		const element = plot;
		if (element) {
			element.addEventListener('wheel', scroll, { passive: false });
			return () => element.removeEventListener('wheel', scroll);
		}
	});

	const across = $derived(width || 640);
	const points = $derived.by(() => {
		if (!visible) {
			return [];
		}
		const byDate = new Map(visible.days.map((day) => [day.date, day]));
		return Array.from({ length: plottedSpan + 1 }, (_, index): Point => {
			const date = addDays(plotted.since, index);
			const day = byDate.get(date);
			const amount = day?.end.value ?? null;
			const value = amount === null ? null : Number(amount);
			return { index, date, amount, value: Number.isFinite(value) ? value : null, day };
		});
	});
	const bounds = $derived.by(() => {
		let low: Point | null = null;
		let high: Point | null = null;
		for (const point of points) {
			if (point.amount === null) continue;
			if (low?.amount == null || compareAmounts(point.amount, low.amount) < 0) low = point;
			if (high?.amount == null || compareAmounts(point.amount, high.amount) > 0) high = point;
		}
		return { low, high };
	});
	const y = $derived.by(() => {
		const low = bounds.low?.value ?? 0;
		const high = bounds.high?.value ?? low;
		const padding = low === high ? Math.max(0.02, Math.abs(low) * 0.005) : 0;
		return scaleLinear([low - padding, high + padding], [BOTTOM, TOP]).nice(TICKS);
	});
	const ticks = $derived(bounds.low ? y.ticks(TICKS) : []);
	const left = $derived(
		Math.max(
			74,
			Math.min(across * 0.44, 16 + Math.max(...ticks.map((tick) => axisMoney(tick).length), 0) * 7)
		)
	);
	const right = $derived(Math.max(left + 1, across - 29));
	const x = $derived(scaleLinear([0, plottedSpan], [left, right]));
	const draw = $derived(
		line<Point>()
			.defined(({ value }) => value !== null)
			.x(({ index }) => x(index))
			.y(({ value }) => y(value ?? 0))
	);
	const axisDates = $derived(
		indices(Math.min(plottedSpan, Math.max(1, Math.floor((right - left) / 104))))
	);
	const links = $derived(indices(Math.min(plottedSpan, 369)));
	const from = $derived(Math.max(0, daysBetween(plotted.since, since)));
	const to = $derived(Math.min(plottedSpan, daysBetween(plotted.since, until)));
	const selected = $derived(to >= from ? points.slice(from, to + 1) : []);
	const dots = $derived(
		points.filter(
			(point, index) =>
				point.value !== null && points[index - 1]?.value == null && points[index + 1]?.value == null
		)
	);
	const selectedDots = $derived(
		selected.filter(
			(point, index) =>
				point.value !== null &&
				(selected.length <= 9 ||
					index === 0 ||
					index === selected.length - 1 ||
					(selected[index - 1]?.value == null && selected[index + 1]?.value == null))
		)
	);
	const at = $derived(points[hover ?? keyboard ?? touched ?? -1]);
	const keyboardPoint = $derived(points[keyboard ?? plottedSpan]);
	const preview = $derived(
		gesture?.canDrag && at && gesture.start !== at.index
			? { from: Math.min(gesture.start, at.index), to: Math.max(gesture.start, at.index) }
			: null
	);
	const title = $derived(
		`${name} from ${formatRecentDate(plotted.since)} to ${formatRecentDate(plotted.until)}`
	);
	const tip = $derived(at ? `${formatRecentDate(at.date)} · ${money(at.amount)}` : '');
	const tipWidth = $derived(Math.min(Math.max(156, tip.length * 7 + 16), across - 6));
	const tipX = $derived(at ? clamp(x(at.index) - tipWidth / 2, 3, across - tipWidth - 3) : 0);
	const tipY = $derived(
		at?.value == null ? TOP + 10 : y(at.value) < 70 ? y(at.value) + 14 : y(at.value) - 43
	);
	const description = $derived.by(() => {
		const first = points[0];
		const last = points.at(-1);
		const extremes =
			bounds.high && bounds.low
				? `High ${say(bounds.high)}. Low ${say(bounds.low)}.`
				: 'No prices in these dates.';
		return first && last ? `First ${say(first)}. Last ${say(last)}. ${extremes}` : extremes;
	});

	function sameWindow(a: Dates, b: Dates): boolean {
		return a.since === b.since && a.until === b.until;
	}

	function clamp(n: number, min: number, max: number): number {
		return Math.max(min, Math.min(n, max));
	}

	function indices(count: number): number[] {
		return Array.from({ length: count + 1 }, (_, index) =>
			Math.round((index * plottedSpan) / Math.max(count, 1))
		);
	}

	function money(amount: string | null): string {
		return amount === null ? 'No price' : formatMoney(amount, main);
	}

	function say(point: Point): string {
		return `${money(point.amount)} on ${formatRecentDate(point.date)}`;
	}

	function axisMoney(tick: number): string {
		const label = formatMoney(String(tick), main);
		return Number.isInteger(tick) ? label.replace(/\.0+(?!\d)/, '') : label;
	}

	function axisDate(index: number): string {
		const date = addDays(plotted.since, index);
		const full = formatRecentDate(date);
		return plotted.since.slice(0, 4) === plotted.until.slice(0, 4)
			? (full.split(',')[0] ?? full)
			: full;
	}

	function dayAddress(date: string): string {
		return changesAddress({ since: addDays(date, -1), until: date, of });
	}

	function plainClick(event: MouseEvent): boolean {
		return (
			event.button === 0 && !event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey
		);
	}

	function chooseDay(index: number) {
		const day = points[index]?.date;
		if (day) {
			onselect({ since: addDays(day, -1), until: day, period: ONE_DAY }, plotted);
		}
	}

	function followDay(event: MouseEvent, index: number) {
		if (plainClick(event)) {
			event.preventDefault();
			chooseDay(index);
		}
	}

	function dayAt(event: PointerEvent): number {
		const bounds = plot?.getBoundingClientRect();
		const local = event.clientX - (bounds?.left ?? 0);
		return clamp(Math.round(x.invert(local)), 0, plottedSpan);
	}

	function pointerDown(event: PointerEvent) {
		if (!plainClick(event) || gesture || !visible) {
			return;
		}
		if (event.pointerType !== 'touch') {
			event.preventDefault();
			dateControl?.focus({ preventScroll: true });
		}
		keyboard = null;
		hover = dayAt(event);
		gesture = { id: event.pointerId, start: hover, canDrag: event.pointerType !== 'touch' };
		plot?.setPointerCapture?.(event.pointerId);
	}

	function pointerMove(event: PointerEvent) {
		if (visible && (!gesture || gesture.id === event.pointerId)) {
			hover = dayAt(event);
		}
	}

	function pointerUp(event: PointerEvent) {
		if (!gesture || gesture.id !== event.pointerId) {
			return;
		}
		const { start, canDrag } = gesture;
		const end = dayAt(event);
		cancelPointer();
		if (start === end) {
			touched = canDrag ? null : end;
			chooseDay(end);
		} else if (canDrag) {
			onselect(
				{
					since: addDays(plotted.since, Math.min(start, end)),
					until: addDays(plotted.since, Math.max(start, end)),
					period: OTHER
				},
				plotted
			);
		}
	}

	function leave(event: PointerEvent) {
		if (
			!gesture &&
			!(
				event.relatedTarget instanceof Element &&
				event.relatedTarget.closest('.ui-worth-line__strip')
			)
		) {
			hover = null;
		}
	}

	function cancelPointer() {
		gesture = null;
		hover = null;
	}

	function press(event: KeyboardEvent) {
		if (event.key === 'Escape') {
			cancelPointer();
			keyboard = null;
			touched = null;
		} else if (event.key === 'Home' || event.key === 'End') {
			event.preventDefault();
			hover = null;
			keyboard = event.key === 'Home' ? 0 : plottedSpan;
		} else if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) {
			event.preventDefault();
			hover = null;
			const step = event.key === 'ArrowLeft' || event.key === 'ArrowDown' ? -1 : 1;
			keyboard = clamp((keyboard ?? plottedSpan) + step, 0, plottedSpan);
		} else if (event.key === 'Enter') {
			event.preventDefault();
			chooseDay(keyboard ?? hover ?? plottedSpan);
		}
	}

	function pan(days: number) {
		const next = moveWindow(today, addDays(view.since, days), span);
		if (!sameWindow(next, view)) onview(next);
	}

	function zoom(factor: number) {
		const next = clamp(Math.round(span * factor), 1, MOST_CHART_DAYS - 1);
		onview(moveWindow(today, addDays(view.since, Math.round((span - next) / 2)), next));
	}

	function scroll(event: WheelEvent) {
		if (
			gesture ||
			event.ctrlKey ||
			event.metaKey ||
			(!event.shiftKey && Math.abs(event.deltaX) <= Math.abs(event.deltaY))
		) {
			return;
		}
		event.preventDefault();
		const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? across : 1;
		wheel += ((event.deltaX || event.deltaY) * unit * Math.max(span, 10)) / across;
		if (Math.abs(wheel) >= 1) {
			pan(Math.trunc(wheel));
			wheel %= 1;
		}
	}
</script>

<section class="ui-worth-line" aria-label="Worth chart" data-stay>
	<div class="ui-worth-line__header">
		<strong>{name} · {rangeWords(plotted.since, plotted.until)}</strong>
		<div class="ui-worth-line__tools">
			<Button
				aria-label="Earlier"
				disabled={view.since <= '0001-01-02'}
				onclick={() => pan(-Math.ceil(span / 2))}>←<span>Earlier</span></Button
			>
			<Button
				aria-label="Later"
				disabled={view.until >= today}
				onclick={() => pan(Math.ceil(span / 2))}><span>Later</span>→</Button
			>
			<Button aria-label="Zoom out" disabled={span + 1 >= MOST_CHART_DAYS} onclick={() => zoom(2)}
				>−<span>Zoom out</span></Button
			>
			<Button aria-label="Zoom in" disabled={span <= 1} onclick={() => zoom(0.5)}
				>+<span>Zoom in</span></Button
			>
			<Button
				disabled={view.since === since && view.until === until}
				onclick={() => onview({ since, until })}>Fit selection</Button
			>
		</div>
	</div>

	{#if isLoading || visible}
		<div
			class="ui-line__plot"
			bind:clientWidth={width}
			role={visible ? 'group' : undefined}
			aria-label={visible ? title : undefined}
			aria-describedby={visible ? `${id}-description ${id}-keyboard` : undefined}
		>
			{#if visible}
				<div
					class="ui-announced ui-worth-line__keyboard"
					role="slider"
					tabindex="0"
					aria-label="Inspect a date"
					aria-valuemin={0}
					aria-valuemax={plottedSpan}
					aria-valuenow={keyboard ?? plottedSpan}
					aria-valuetext={keyboardPoint ? say(keyboardPoint) : title}
					aria-describedby="{id}-description {id}-keyboard"
					bind:this={dateControl}
					onblur={() => (keyboard = null)}
					onkeydown={press}
				></div>
				<svg
					class="ui-line__drawing ui-worth-line__drawing"
					viewBox="0 0 {across} {HEIGHT}"
					height={HEIGHT}
					bind:this={plot}
					role="group"
					onpointerdown={pointerDown}
					onpointermove={pointerMove}
					onpointerup={pointerUp}
					onpointercancel={cancelPointer}
					onlostpointercapture={cancelPointer}
					onpointerleave={leave}
				>
					<desc id="{id}-description">{description}</desc>
					{#if selected.length && (from > 0 || to < plottedSpan)}
						<rect
							class="ui-worth-line__band"
							x={x(from)}
							y={TOP}
							width={Math.max(4, x(to) - x(from))}
							height={BOTTOM - TOP}
						/>
					{/if}
					{#each ticks as tick (tick)}
						<line class="ui-line__rule" x1={left} x2={right} y1={y(tick)} y2={y(tick)} />
						<text class="ui-line__label" x={left - 9} y={y(tick) + 4} text-anchor="end"
							>{axisMoney(tick)}</text
						>
					{/each}
					{#each axisDates as index (index)}
						<text
							class="ui-line__label"
							x={x(index)}
							y={BOTTOM + 23}
							text-anchor={across < 440 && index === plottedSpan ? 'end' : 'middle'}
							>{axisDate(index)}</text
						>
					{/each}
					<path class="ui-line__path" d={draw(points)} />
					{#each dots as point (point.index)}
						<circle
							class="ui-worth-line__point"
							data-context
							cx={x(point.index)}
							cy={y(point.value ?? 0)}
							r="3"
						/>
					{/each}
					{#if selected.length}
						<path class="ui-line__path" data-period d={draw(selected)} />
						{#each selectedDots as point (point.index)}
							<circle
								class="ui-worth-line__point"
								cx={x(point.index)}
								cy={y(point.value ?? 0)}
								r="4.5"
							/>
						{/each}
					{/if}
					{#if preview}
						<rect
							class="ui-worth-line__band"
							data-preview
							x={x(preview.from)}
							y={TOP}
							width={x(preview.to) - x(preview.from)}
							height={BOTTOM - TOP}
						/>
					{/if}
					{#if at}
						<line
							class="ui-worth-line__guide"
							x1={x(at.index)}
							x2={x(at.index)}
							y1={TOP}
							y2={BOTTOM}
						/>
						{#if at.value !== null}
							<circle class="ui-worth-line__point" cx={x(at.index)} cy={y(at.value)} r="5" />
						{/if}
						<rect class="ui-worth-line__tip" x={tipX} y={tipY} width={tipWidth} height="29" />
						<text
							class="ui-worth-line__tip-text"
							x={tipX + tipWidth / 2}
							y={tipY + 19}
							text-anchor="middle">{tip}</text
						>
					{/if}
					{#each links as index, place (index)}
						{@const point = points[index]}
						{#if point}
							{@const start = (x(links[place - 1] ?? index) + x(index)) / 2}
							{@const end = (x(links[place + 1] ?? index) + x(index)) / 2}
							<a
								class="ui-worth-line__day-link"
								href={dayAddress(point.date)}
								aria-label="{formatRecentDate(point.date)}, {money(point.amount)}"
								tabindex="-1"
								data-sveltekit-noscroll
								onclick={(event) => followDay(event, index)}
							>
								<rect class="ui-line__day" x={start} y={0} width={end - start} height={HEIGHT} />
							</a>
						{/if}
					{/each}
				</svg>
			{/if}

			<div class="ui-worth-line__strip" role="group" onpointerleave={leave}>
				{#if preview}
					<span
						>Release to select {rangeWords(
							addDays(plotted.since, preview.from),
							addDays(plotted.since, preview.to)
						)}</span
					>
				{:else if at}
					<a
						href={dayAddress(at.date)}
						tabindex="-1"
						onclick={(event) => followDay(event, at.index)}>{formatRecentDate(at.date)}</a
					>
					<strong class="ui-amount">{money(at.amount)}</strong>
					{#if at.day && at.amount !== null}
						<span
							>Daily change <span class="ui-amount" data-sign={signOf(at.day.change)}
								>{formatGain(at.day.change, main)}</span
							></span
						>
					{/if}
				{:else if bounds.high && bounds.low}
					<span
						>High <strong class="ui-amount">{money(bounds.high.amount)}</strong> on {formatRecentDate(
							bounds.high.date
						)}</span
					>
					<span class="ui-worth-line__separator" aria-hidden="true">·</span>
					<span
						>Low <strong class="ui-amount">{money(bounds.low.amount)}</strong> on {formatRecentDate(
							bounds.low.date
						)}</span
					>
				{:else if visible}
					<span>No price in these dates.</span>
				{/if}
				{#if isLoading}
					<span class="ui-worth-line__quiet" role="status">Loading chart…</span>
				{/if}
			</div>
		</div>
	{/if}
	{#if problem !== null}
		<LoadProblem
			reason={problem}
			onretry={async () => {
				await load?.();
			}}
			findLoaded={() => dateControl}
		/>
	{/if}
	{#if visible}
		<p class="ui-worth-line__hint">
			{#if to < from}
				The selected dates are outside this view. Choose Fit selection to see them.
			{:else}
				Click a day or drag a range to update the report. Scroll sideways to pan.
			{/if}
		</p>
	{/if}
	<p id="{id}-keyboard" class="ui-announced">
		Use the arrow keys to inspect a date and Enter to open its report.
	</p>
	<p class="ui-announced" role="status">{keyboard !== null && at ? say(at) : ''}</p>
</section>
