<script lang="ts" module>
	export interface KeyValueItem {
		term: string;
		value: string;
		/** An amount before the value. Those of a list end below each other. */
		figure?: string;
		mono?: boolean;
	}
</script>

<script lang="ts">
	interface Props {
		items: KeyValueItem[];
		class?: string;
	}

	let { items, class: className }: Props = $props();

	const classes = $derived(className ? `ui-kv-list ${className}` : 'ui-kv-list');
</script>

<dl class={classes} data-ui="kv-list">
	{#each items as item, index (`${item.term}-${index}`)}
		<div class="ui-kv-list__row" data-ui="kv-row">
			<dt class="ui-kv-list__term" data-ui="kv-term">{item.term}</dt>
			<dd
				class={item.mono ? 'ui-kv-list__value ui-kv-list__value--mono' : 'ui-kv-list__value'}
				data-ui="kv-value"
				data-mono={item.mono ? 'true' : undefined}
			>
				{#if item.figure}<span class="ui-kv-list__figure" data-ui="kv-figure">{item.figure}</span
					>{/if}
				{item.value}
			</dd>
		</div>
	{/each}
</dl>
