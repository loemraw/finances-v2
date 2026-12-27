<script lang="ts">
	/**
	 * A sentence in which no amount is split over two lines: a minus sign that stays behind on the
	 * first one makes money out look like money in. The text itself is as given.
	 */
	let { text }: { text: string } = $props();

	const NUMBER = String.raw`\d[\d,]*(?:\.\d+)?`;
	/** Money such as −$5.00 or CA$5.00, or a number of something such as −5 VTI. Nothing else splits. */
	const AMOUNT = new RegExp(
		String.raw`([+\u2212-]?(?:[A-Z]{0,3}\p{Sc}${NUMBER}|${NUMBER} [A-Z][A-Z\d.]*(?![\p{L}\d])))`,
		'u'
	);

	/** The amounts are at the odd places. */
	const parts = $derived(text.split(AMOUNT));
</script>

{#each parts as part, index (index)}{#if index % 2}<span class="ui-amount">{part}</span
		>{:else}{part}{/if}{/each}
