<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		label: string;
		class?: string;
		children: Snippet;
	}

	let { label, class: className, children }: Props = $props();

	const classes = $derived(className ? `ui-table ${className}` : 'ui-table');
</script>

<!--
	On a phone each row folds into two lines. `data-fold` on a cell says where it goes: "main",
	"detail" (under the name), "figure" (right), "action" (right, under the figure), "all" (the whole
	width) or "hide". Transactions also have "category" and "account", placed in patterns.css, and stay
	folded for longer.
-->
<table class={classes} data-ui="table" aria-label={label}>
	{@render children()}
</table>
