#!/usr/bin/env python3
"""
publish.py — Portfolio chapter publisher

Usage:
    python publish.py <chapter.qmd> [image1.png image2.jpg ...]

Copies the markdown/qmd file to chapters/ with a slugified filename, copies
images to images/, registers the chapter under the right part in
_quarto.yml, adds a portfolio card to index.qmd, then commits and pushes.
"""

import os
import re
import sys
import shutil
import subprocess
from datetime import date

REPO_ROOT     = os.path.dirname(os.path.abspath(__file__))
CHAPTERS_DIR  = os.path.join(REPO_ROOT, "chapters")
IMAGES_DIR    = os.path.join(REPO_ROOT, "images")
INDEX_FILE    = os.path.join(REPO_ROOT, "index.qmd")
QUARTO_CONFIG = os.path.join(REPO_ROOT, "_quarto.yml")
SITE_URL      = "https://jensennhu.github.io"


# ── Helpers ──────────────────────────────────────────────────────────────────

def slugify(title):
    slug = title.lower()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_]+", "-", slug)
    return slug.strip("-")


def extract_title(md_path):
    with open(md_path, "r") as f:
        content = f.read()
    match = re.search(r"^---\s*\n.*?^title:\s*(.+?)\s*$.*?^---", content, re.MULTILINE | re.DOTALL)
    if not match:
        print("Error: could not find 'title' in frontmatter of the markdown file.")
        sys.exit(1)
    return match.group(1).strip().strip("'\"")


# ── index.qmd ────────────────────────────────────────────────────────────────

def get_categories():
    """Return category names from '## ' headings in index.qmd, in order."""
    with open(INDEX_FILE, "r") as f:
        content = f.read()
    return re.findall(r"^## (.+?)\s*$", content, re.MULTILINE)


def update_index(title, chapter_path, category, subtitle="", cover_image=""):
    """Inject a new portfolio card into the correct section of index.qmd."""
    with open(INDEX_FILE, "r") as f:
        content = f.read()

    img_tag = (
        f'    <img src="/images/{cover_image}" alt="{title}">\n'
        if cover_image else ""
    )
    new_card = (
        f'  <a href="{chapter_path}" class="portfolio-item">\n'
        f'{img_tag}'
        f'    <div class="overlay">\n'
        f'      <div class="title">{title}</div>\n'
        f'      <div class="subtitle">{subtitle}</div>\n'
        f'    </div>\n'
        f'  </a>\n'
    )

    # Find the section's fenced ```{=html} portfolio-grid block and insert before its closing </div>
    new_content, n = re.subn(
        rf'(## {re.escape(category)}\n\n```{{=html}}\n<div class="portfolio-grid">\n(?:.*\n)*?)(</div>\n```)',
        lambda m: m.group(1) + new_card + m.group(2),
        content,
        count=1,
    )

    if n == 0:
        # Category not found — append a new section at the end of the file
        new_section = (
            f'\n## {category}\n\n'
            f'```{{=html}}\n'
            f'<div class="portfolio-grid">\n'
            f'{new_card}'
            f'</div>\n'
            f'```\n'
        )
        new_content = content.rstrip() + "\n" + new_section

    with open(INDEX_FILE, "w") as f:
        f.write(new_content)


# ── _quarto.yml ──────────────────────────────────────────────────────────────

def update_quarto_chapters(chapter_path, category):
    """Register the new chapter under the right part in _quarto.yml's book.chapters list."""
    with open(QUARTO_CONFIG, "r") as f:
        content = f.read()

    part_block_re = rf'(    - part: "{re.escape(category)}"\n      chapters:\n(?:        - .+\n)+)'
    new_content, n = re.subn(
        part_block_re,
        lambda m: m.group(1) + f"        - {chapter_path}\n",
        content,
        count=1,
    )

    if n == 0:
        # Part not found — add a new part block right before the 'format:' key
        new_part = (
            f'    - part: "{category}"\n'
            f'      chapters:\n'
            f'        - {chapter_path}\n\n'
        )
        new_content, n2 = re.subn(r"\nformat:\n", "\n" + new_part + "format:\n", content, count=1)
        if n2 == 0:
            print("Warning: could not find 'format:' key in _quarto.yml — appending part at end.")
            new_content = content.rstrip() + "\n\n" + new_part

    with open(QUARTO_CONFIG, "w") as f:
        f.write(new_content)


# ── Images ────────────────────────────────────────────────────────────────────

def copy_images(image_paths):
    copied = []
    for img_path in image_paths:
        if not os.path.isfile(img_path):
            print(f"Warning: image not found, skipping: {img_path}")
            continue
        dest = os.path.join(IMAGES_DIR, os.path.basename(img_path))
        if os.path.exists(dest):
            print(f"Warning: image already exists, skipping: {os.path.basename(img_path)}")
            continue
        shutil.copy2(img_path, dest)
        copied.append(dest)
        print(f"Copied image: {os.path.basename(img_path)} → images/")
    return copied


# ── Git ───────────────────────────────────────────────────────────────────────

def git_commit_and_push(title, chapter_dest, image_dests):
    files_to_stage = [chapter_dest, QUARTO_CONFIG, INDEX_FILE] + image_dests
    subprocess.run(["git", "add"] + files_to_stage, cwd=REPO_ROOT, check=True)
    subprocess.run(["git", "commit", "-m", f"Add chapter: {title}"], cwd=REPO_ROOT, check=True)
    result = subprocess.run(["git", "push"], cwd=REPO_ROOT)
    if result.returncode != 0:
        print("Warning: git push failed. Files saved locally — push manually when ready.")
    else:
        print("Pushed to GitHub.")


# ── CLI entry point ───────────────────────────────────────────────────────────

def main():
    if len(sys.argv) < 2:
        print("Usage: python publish.py <chapter.qmd> [image1.png image2.jpg ...]")
        sys.exit(1)

    md_path     = sys.argv[1]
    image_paths = sys.argv[2:]

    if not os.path.isfile(md_path):
        print(f"Error: file not found: {md_path}")
        sys.exit(1)

    title = extract_title(md_path)
    slug  = slugify(title)

    # ── Date ──
    date_input = input("Chapter date? [YYYY-MM-DD, leave blank for today]: ").strip()
    if date_input:
        try:
            chapter_date = date.fromisoformat(date_input)
        except ValueError:
            print(f"Invalid date '{date_input}', using today.")
            chapter_date = date.today()
    else:
        chapter_date = date.today()

    chapter_filename = f"{slug}.qmd"
    chapter_dest     = os.path.join(CHAPTERS_DIR, chapter_filename)
    chapter_path     = f"chapters/{chapter_filename}"

    if os.path.exists(chapter_dest):
        print(f"Error: chapter already exists at chapters/{chapter_filename}")
        sys.exit(1)

    # Copy chapter (inject date into frontmatter)
    with open(md_path, "r") as f:
        src = f.read()
    if "date:" not in src:
        src = re.sub(r"(^---\s*\n)", rf"\1date: {chapter_date}\n", src, count=1)
    with open(chapter_dest, "w") as f:
        f.write(src)
    print(f"Created chapter: chapters/{chapter_filename}")

    # Copy images
    image_dests = copy_images(image_paths)

    print(f"Chapter path: {chapter_path}")

    # ── Category ──
    categories = get_categories()
    print("\nCategories (from index.qmd):")
    for i, cat in enumerate(categories, 1):
        print(f"  {i}. {cat}")
    print(f"  {len(categories) + 1}. New category")

    choice = input("\nAdd to which category? Enter number or name: ").strip()
    try:
        idx = int(choice) - 1
        category = categories[idx] if 0 <= idx < len(categories) else input("New category name: ").strip()
    except ValueError:
        category = choice

    # ── index.qmd card info ──
    subtitle     = input("Card subtitle (e.g. 'Python + R + Scikit-learn'): ").strip()
    print(f"\nImages in images/: {', '.join(os.listdir(IMAGES_DIR)) or 'none'}")
    cover_image  = input("Cover image filename (leave blank for none): ").strip()

    # Update files
    update_quarto_chapters(chapter_path, category)
    print(f"Registered chapter under '{category}' in _quarto.yml.")

    update_index(title, chapter_path, category, subtitle, cover_image)
    print(f"Updated index.qmd under '{category}'.")

    git_commit_and_push(title, chapter_dest, image_dests)

    print(f"\nDone! Once the publish workflow runs, your chapter will be live at:")
    print(f"  {SITE_URL}/chapters/{slug}.html")
    print("(Allow a minute or two for GitHub Actions to build.)")


if __name__ == "__main__":
    main()
