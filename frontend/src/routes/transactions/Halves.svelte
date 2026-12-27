<script lang="ts">
	import { tick } from 'svelte';
	import { Button, SavingNote } from '$lib/ui';
	import { describeChange, describeHalf, type Names, type Transaction } from './data';
	import { keptText } from './kept.svelte';

	interface Props {
		transaction: Transaction;
		/** What could be its other half. */
		halves: Transaction[];
		names: Names;
		disabled: boolean;
		/** The one to join it with, which is asked about first. */
		chosen: Transaction | null;
		joining: boolean;
		/** Something is typed that isn't saved. */
		isTyped: boolean;
		onjoin: (other: Transaction) => void;
		/** It's a move, but with something else. */
		onother: () => void;
		onclose: () => void;
	}

	let {
		transaction,
		halves,
		names,
		disabled,
		chosen = $bindable(),
		joining,
		isTyped,
		onjoin,
		onother,
		onclose
	}: Props = $props();

	let question: HTMLElement | undefined = $state();

	/** Joining goes by what's in the books, so it would lose what's typed for one of them. */
	const cannotJoin = (other: Transaction) => isTyped || keptText(other.id) !== undefined;
	/** Where the money left comes first, as in the move. */
	const both = $derived(
		chosen
			? [transaction, chosen].toSorted((a, b) => Number(isArriving(a)) - Number(isArriving(b)))
			: []
	);

	const isArriving = ({ change }: Transaction) => !change[0]?.quantity.startsWith('-');

	async function choose(other: Transaction) {
		chosen = other;
		await tick();
		question?.focus();
	}
</script>

{#if chosen === null}
	<div class="ui-stack ui-stack--sm">
		<p id="halves-{transaction.id}">Could be its other half</p>
		<ul class="ui-choices" aria-labelledby="halves-{transaction.id}" tabindex="-1" data-halves>
			{#each halves as half (half.id)}
				<li>
					<Button
						class="ui-choices__choice"
						disabled={disabled || cannotJoin(half)}
						onclick={() => choose(half)}>{describeHalf(half, names)}</Button
					>
				</li>
			{/each}
		</ul>
		{#if halves.some(cannotJoin)}
			<p>Save what you typed first. Only what's saved can be joined.</p>
		{/if}
		<div><Button onclick={onother}>Another account</Button></div>
	</div>
{:else}
	<div
		class="ui-stack ui-stack--sm"
		role="group"
		aria-labelledby="join-{transaction.id}"
		tabindex="-1"
		bind:this={question}
	>
		<p id="join-{transaction.id}">Join these two into one move?</p>
		<ul class="ui-rows">
			{#each both as half (half.id)}
				<li class="ui-rows__item">
					<div class="ui-rows__line">
						<span>{describeHalf(half, names)}</span>
						<span class="ui-rows__figure">{describeChange(half).join(', ')}</span>
					</div>
				</li>
			{/each}
		</ul>
		<div class="ui-form__actions">
			<Button
				variant="primary"
				disabled={disabled || cannotJoin(chosen)}
				onclick={() => chosen && onjoin(chosen)}>Join them</Button
			>
			<Button disabled={joining} onclick={onclose}>Keep both</Button>
			<SavingNote saving={joining} />
		</div>
	</div>
{/if}
