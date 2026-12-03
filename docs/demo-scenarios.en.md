---
type: doc
schema_version: 1
updated: 2026-11-22
status: implemented
---

# Guided demo: find the record behind an answer

[Русский](demo-scenarios.md) · English

> Yesterday you made a decision, put something away or noticed a detail. Today, ask about it in your own words and open the record that supports the answer.

The [local guide](http://127.0.0.1:8765/) uses one vault. Start in any area, read the answer and check the original lines of Markdown. The home page shows which examples you have completed. The records, aliases and guided questions come from the [English entries in the sample dataset](../examples/scenarios.json). [Start the guide](../README.md).

## Choose a starting point

| Area | Records to explore | What to try |
|---|---|---|
| **IT project management** | Two projects with different outcomes. **Order database migration** moves the database to a new cluster. **Support portal launch** gives customers a way to contact support. | Ask about the pre-cutover check for the project you remember as **Beacon**. Then ask about **Orbit** and its sign-in decision. Compare each original with its project’s outcome. |
| **Personal life** | **Travel checklist**, also known as the travel kit. | Ask **“Where is the spare key from the travel kit?”** Open the source in the checklist. The English example reads **“The spare key is in the blue pouch.”** |
| **Perfumery** | The note **Cedar trial**, also known as **Cedar**. | Ask what remained after two hours and open the journal entry. Ask about the same sample after a full day. Check which interval the observer actually recorded. |

## Walk through an example

**Ask your own question.** Open the records search from the home page or any example. “What did we decide for Beacon and Orbit?” addresses two projects. Each excerpt has its own file-and-line link. Open both sources beside the answer, or open either link in a new tab. Use the same field for the travel checklist and fragrance observation.

**Choose a question.** Each area has an illustrated card on the home page. In the IT example each question identifies its project and objective. Start anywhere and visit the areas in any order.

**Check the answer.** Read the question, short answer and its Markdown excerpt with title and line numbers. **Open source** rereads the cited passage from the demo vault. On a narrow screen, it appears beneath the answer. Headings, spacing and the line marker keep the passage identifiable even without color. The answer and path come from the current vault.

**Visit another area.** After opening the source, follow the link to the other areas. The technical decision belongs to a project with an outcome. The reminder and observation need only a title, text and area. In each case you can save a record and later retrieve it using familiar words.

## What would you like to remember?

Try the same steps in your own working copy. Choose a topic and one detail you would want to look up again.

1. Select **Add your own area** and name a topic.
2. Give the first note a title, record a fact and select **Save area**.
3. Ask a question on the area page and open the highlighted line. Reload and find the note under **My areas**. Open the same folder in a new assistant chat using the [setup guide](../README.md).

You can repeat this sequence in an empty vault of your own. Later, add a finite project or choose a review format for the area. The [roadmap (Russian)](../ROADMAP.md) describes the planning, Gantt and reporting work.

After the walkthrough, **Remove demo data** offers to archive the example files and continue working in this folder. The preview counts the files to archive and the examples that will stay. After confirmation, your own area and note appear in the working dashboard. [Switch to your own records](guide.en.md#remove-demo-data-and-keep-your-own-records)

## Check that the walkthrough worked

Try the walkthrough with another person. They should be able to start in any of the three areas, visit the others and name the file that supports each answer. In the IT example, they can distinguish the migration agreement from the launch agreement. In the personal and perfumery examples, they can open the original note. Finally, they can choose a new subject, add a fact and find it from a new chat. Record observations from this exercise separately from the automated example tests.
