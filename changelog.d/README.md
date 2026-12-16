# Changelog files

Don't edit [CHANGELOG.md](../CHANGELOG.md) in a pull request. Add a file to this folder instead, named after your pull request's number, for example `changelog.d/1234.md`. Open the pull request first to get its number, then add the file. Each pull request adds its own file, so pull requests don't conflict over `CHANGELOG.md`.

When a release is prepared, a maintainer adds the entries to `CHANGELOG.md` under the release's version heading and deletes the files.

## Format

Use the headings from `CHANGELOG.md`, and write each entry as a list item. Don't add a link to the pull request: it's added from the file name when the files are merged.

```markdown
### Added
#### Objects
- Added the `wifi` object describing IEEE 802.11 network identity, radio and security attributes.
#### Dictionary Attributes
- Added `ssid`, `bssid`, `band` and `band_id` attributes.

### Description changes
- Corrected the `type_uid` example in the `observable` object's description.
```

| Section | Sub-heading |
|---|---|
| `### Added`, `### Improved` | Required, one of: `#### Categories`, `#### Event Classes`, `#### Profiles`, `#### Objects`, `#### Observables`, `#### Platform Extensions`, `#### Dictionary Attributes` |
| `### Description changes`, `### Bugfixes`, `### Deprecated`, `### Breaking changes`, `### Misc` | None: entries go directly under the section |

An entry can wrap onto several lines; they're joined into one. Write entries the way the existing ones in `CHANGELOG.md` are written: start with what changed, such as `Added`, `Changed` or `Deprecated`, and put schema names in backticks.

## Description changes

A change to the caption or description of an existing item (a category, event class, profile, object, attribute or enum value) goes under `### Description changes`. This includes overriding an attribute's description in an event class or object, and correcting a description that's wrong; `### Bugfixes` is for other errors, such as a wrong type or constraint. When a pull request also adds or changes something else, its description changes still go under `### Description changes`, as entries of their own, so every description change is listed in one place. A new item's caption and description are part of its `### Added` entry. The section has no sub-headings, so name the item in the entry, as the example above does.

## When you don't need one

- A pull request that doesn't change the schema (`events/`, `objects/`, `profiles/`, `extensions/`, `metaschema/`, `dictionary.json`, `categories.json` or `extensions.md`) doesn't need a file.
- A change that only fixes typos, grammar or formatting in captions or descriptions doesn't need an entry. A maintainer adds the `skip changelog` label so the check passes.

## Checking your file

```bash
python .github/scripts/changelog.py check
```

```bash
python .github/scripts/changelog.py preview
```

`check` validates every file in this folder, and `preview` prints the next release's section of `CHANGELOG.md` with the files added. The Changelog check on pull requests runs the same validation and makes sure a pull request that changes the schema adds its file and doesn't edit `CHANGELOG.md`.

## Preparing a release

In the release prep pull request, run:

```bash
python .github/scripts/release.py prep
```

It runs `python .github/scripts/changelog.py build`, sets the release version in place of the `-dev` version, and updates the spellcheck word list. After the release is published, `release.py next` starts the next version. Run `release.py --help` for details.

`changelog.py build` adds the release's section to `CHANGELOG.md`, such as `## [v1.10.0] - Feb 2nd, 2027`, right below `## [Unreleased]`. The version comes from `version.json`, without `-dev`, and the date is today; to set another date, run `release.py prep --date "Feb 2nd, 2027"`. If the section already exists, the entries are added to it.

Each entry goes under its heading in pull request order, with its pull request link, and the files in this folder are deleted (except this README). Anything still listed under `Unreleased`, from pull requests that edited `CHANGELOG.md` directly, becomes part of the release, as it does when the version heading is added by hand. Because the pull request deletes the files, the Changelog check doesn't ask it for a file of its own.
