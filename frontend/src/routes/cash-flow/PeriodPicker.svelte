<script lang="ts">
	import { untrack } from 'svelte';
	import { DayField, SelectField } from '$lib/ui';
	import { KINDS, switchTo, type Period, type PeriodKind } from './data';

	let { today, period, onask }: { today: string; period: Period; onask: (period: Period) => void } =
		$props();

	let error = $state<string | undefined>();
	/** What was chosen, until it's answered. Another choice in the meantime adds to it. */
	let chosen = $state.raw<Period | null>(null);
	/** What was last asked for. */
	let sent: Period | null = null;
	const shown = $derived(chosen ?? period);

	$effect(() => {
		const { kind, from, to } = period;
		untrack(() => {
			const isAnswer = sent?.kind === kind && sent.from === from && sent.to === to;
			// An answer to what was chosen before leaves alone what's being put right.
			if (!error || !isAnswer) {
				chosen = null;
				error = undefined;
			}
			sent = null;
		});
	});

	function ask(next: Period) {
		error = undefined;
		chosen = sent = next;
		onask(next);
	}

	function choose(days: { from?: string; to?: string }) {
		const next = { ...shown, ...days };
		if (next.from <= next.to) {
			ask(next);
		} else {
			chosen = next;
			error = "The first day can't be after the last one";
		}
	}

	function chooseKind(kind: PeriodKind) {
		ask(switchTo(kind, error ? (sent ?? period) : shown, today));
	}
</script>

<div class="ui-period">
	<SelectField
		label="Period"
		options={KINDS}
		value={shown.kind}
		onchoose={(kind) => chooseKind(kind as PeriodKind)}
	/>
	{#if shown.kind === 'days'}
		<DayField label="From" value={shown.from} onchoose={(from) => choose({ from })} {error} />
		<DayField label="To" value={shown.to} onchoose={(to) => choose({ to })} />
	{/if}
</div>
