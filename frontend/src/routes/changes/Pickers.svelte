<script lang="ts">
	import { tick } from 'svelte';
	import { addDays } from '$lib/days';
	import { formatRecentDate } from '$lib/format';
	import { DayField, SelectField } from '$lib/ui';
	import type { Account } from '../accounts/data';
	import { dayOfStep, ofOptions, OTHER, periodOptions, type Period, type Selection } from './data';

	interface Props extends Selection {
		today: string;
		accounts: Account[];
		onask: (asked: Partial<Selection>) => void;
	}

	let { today, since, until, of, period, accounts, onask }: Props = $props();

	let sinceError = $state<string | undefined>();
	let untilError = $state<string | undefined>();
	let element: HTMLElement | undefined = $state();

	$effect(() => {
		void since;
		void until;
		sinceError = untilError = undefined;
	});

	async function choosePeriod(id: string) {
		sinceError = untilError = undefined;
		const day = dayOfStep(id, until);
		onask({ period: id as Period, ...(day === null ? {} : { since: day }) });
		if (id === OTHER) {
			await tick();
			element?.querySelector<HTMLElement>('.ui-period__since input')?.focus();
		}
	}

	function chooseSince(day: string) {
		sinceError = day < until ? undefined : `Choose a day before ${formatRecentDate(until)}`;
		if (!sinceError) {
			onask({ since: day });
		}
	}

	function chooseUntil(day: string) {
		untilError =
			day > today
				? "Choose a day that isn't after today"
				: period === OTHER && day <= since
					? `Choose a day after ${formatRecentDate(since)}`
					: undefined;
		if (!untilError) {
			onask({ until: day, since: dayOfStep(period, day) ?? since });
		}
	}
</script>

<div class="ui-period ui-period--changes" bind:this={element} data-stay>
	<SelectField
		label="View"
		class="ui-period__view"
		options={ofOptions(accounts)}
		value={of ?? ''}
		onchoose={(id) => onask({ of: id || null })}
	/>
	<SelectField
		label="Period"
		class="ui-period__preset"
		options={periodOptions}
		value={period}
		onchoose={(id) => void choosePeriod(id)}
	/>
	{#if period === OTHER}
		<DayField
			label="From"
			class="ui-period__since"
			value={since}
			max={addDays(until, -1)}
			error={sinceError}
			onchoose={chooseSince}
		/>
	{/if}
	<DayField
		label={period === OTHER ? 'To' : 'Ending'}
		class={period === OTHER ? 'ui-period__until' : 'ui-period__ending'}
		value={until}
		max={today}
		error={untilError}
		onchoose={chooseUntil}
	/>
</div>
