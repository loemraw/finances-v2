<script lang="ts">
	import { DayField, SelectField } from '$lib/ui';
	import { KINDS, switchTo, type Period, type PeriodKind } from './data';

	let { today, period, onask }: { today: string; period: Period; onask: (period: Period) => void } =
		$props();

	let error = $state<string | undefined>();

	$effect(() => {
		void period;
		error = undefined;
	});

	function choose(days: { from?: string; to?: string }) {
		const next = { ...period, ...days };
		error = next.from <= next.to ? undefined : "The first day can't be after the last one";
		if (!error) {
			onask(next);
		}
	}
</script>

<div class="ui-period">
	<SelectField
		label="Period"
		options={KINDS}
		value={period.kind}
		onchoose={(kind) => onask(switchTo(kind as PeriodKind, period, today))}
	/>
	{#if period.kind === 'days'}
		<DayField label="From" value={period.from} onchoose={(from) => choose({ from })} {error} />
		<DayField label="To" value={period.to} onchoose={(to) => choose({ to })} />
	{/if}
</div>
