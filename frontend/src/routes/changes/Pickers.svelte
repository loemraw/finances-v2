<script lang="ts">
	import { tick } from 'svelte';
	import { formatRecentDate } from '$lib/format';
	import { today } from '$lib/input';
	import { DayField, SelectField } from '$lib/ui';
	import type { Account } from '../accounts/data';
	import { dayOfStep, ofOptions, OTHER, sinceFor, sinceOptions, stepOf } from './data';

	interface Props {
		since: string;
		until: string;
		of: string | null;
		accounts: Account[];
		onask: (asked: { since?: string; until?: string; of?: string | null }) => void;
	}

	let { since, until, of, accounts, onask }: Props = $props();

	/** Someone wants another day than the list has, and hasn't chosen it yet. */
	let isOther = $state(false);
	let sinceError = $state<string | undefined>();
	let untilError = $state<string | undefined>();
	let element: HTMLElement | undefined = $state();

	const step = $derived(isOther ? OTHER : stepOf(since, until));

	$effect(() => {
		void since;
		void until;
		isOther = false;
		sinceError = untilError = undefined;
	});

	async function chooseStep(id: string) {
		const day = dayOfStep(id, until);
		sinceError = undefined;
		isOther = day === null;
		if (day !== null) {
			onask({ since: day });
		} else {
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
		untilError = day <= today() ? undefined : "Choose a day that isn't after today";
		if (!untilError) {
			onask({ until: day, since: sinceFor(day, since, until) });
		}
	}
</script>

<div class="ui-period" bind:this={element} data-stay>
	<SelectField
		label="Of"
		class="ui-period__of"
		options={ofOptions(accounts)}
		value={of ?? ''}
		onchoose={(id) => onask({ of: id || null })}
	/>
	<SelectField
		label="Since"
		options={sinceOptions(until)}
		value={step}
		onchoose={(id) => void chooseStep(id)}
	/>
	{#if step === OTHER}
		<DayField
			label="Since the end of"
			class="ui-period__since"
			value={since}
			max={until}
			error={sinceError}
			onchoose={chooseSince}
		/>
	{/if}
	<DayField label="Until" value={until} max={today()} error={untilError} onchoose={chooseUntil} />
</div>
