# Scarlett catalogue

The themes and plugins listed for [Scarlett](https://github.com/Eltarras/scarlett), a controller-first game launcher for Windows. Every file here was checked by Scarlett's own checker and looked at by a person before it was listed.

Browse it at <https://eltarras.github.io/scarlett/themes/>. Entries marked as samples come from Scarlett's theme guide.

## What is here

| Path | What |
| --- | --- |
| `themes/<id>/entry.json` | Who owns the entry, its tags and its listed versions. |
| `themes/<id>/<version>/<id>-<version>.scarlett-theme` | The file as it was checked. It never changes once listed. |
| `themes/<id>/src/` | The newest version unpacked, so a change between versions can be read. |
| `themes/<id>/shots/` | Its screenshots. |
| `catalogue.json` | Featured entries, and the list of entries Scarlett is told to refuse. |
| `tools/` | The checks, and the program that builds the published index. |

Nothing is published from here by hand. When a pull request is merged, a workflow builds one index of everything listed and publishes it with the files:

`https://eltarras.github.io/scarlett-catalogue/v1/index.json`

Scarlett's website draws its gallery from that file.

## Sending a theme

Themes are sent on Scarlett's website: <https://eltarras.github.io/scarlett/themes/upload.html>. Uploading there opens soon. Every theme is checked here with the same code Scarlett's import uses, and a person looks at it before it is listed.

The **Test a submission** form under Issues is the catalogue's own test road. Only the owner's issues are checked.

A theme's `id` belongs to the account that first sent it; only that account can send a new version.

## Licences

Each theme belongs to its maker and is shared under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The catalogue's own tools and workflows are under the MIT licence ([LICENSE](LICENSE)); that file doesn't cover the themes. What a maker agrees to is in [RULES.md](RULES.md).

Scarlett is an independent project. Not affiliated with Microsoft, ASUS or Lenovo.
