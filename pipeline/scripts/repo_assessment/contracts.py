"""Repository identities and independently checked source citations."""
import hashlib
import importlib.util
import json
from pathlib import Path, PurePosixPath
import re
from urllib.parse import urlsplit
from .behavior import CODE_SUFFIXES, behavior_evidence


def repository_identity(value):
    parsed = urlsplit(value.strip())
    if parsed.scheme != "https" or parsed.hostname != "github.com" or parsed.query or parsed.fragment:
        raise ValueError("Use a public https://github.com/OWNER/REPOSITORY URL.")
    if parsed.username or parsed.password or parsed.port:
        raise ValueError("Repository URLs must not contain credentials or a port.")
    pieces = parsed.path.rstrip("/").split("/")
    if len(pieces) != 3:
        raise ValueError("Repository URL must identify exactly one GitHub repository.")
    owner, name = pieces[1], pieces[2].removesuffix(".git")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise ValueError("Invalid repository owner or name.")
    if owner in (".", "..") or name in (".", ".."):
        raise ValueError("Invalid repository path.")
    key = owner.lower() + "/" + name.lower()
    identifier = re.sub(r"[^a-z0-9-]", "-", owner.lower() + "-" + name.lower())[:60]
    identifier += "-" + hashlib.sha256(key.encode()).hexdigest()[:10]
    return {"key": key, "id": identifier, "url": "https://github.com/" + owner + "/" + name}


def safe_source_path(value):
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise ValueError("Evidence path must be a repository-relative POSIX path.")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in (".", "..") for part in value.split("/")):
        raise ValueError("Evidence path cannot leave the repository.")
    if str(path) != value:
        raise ValueError("Evidence path must be normalized.")
    return value


def extract_form(text):
    text = text.strip()
    if text.startswith("```json") and text.endswith("```"):
        text = text[7:-3].strip()
    elif text.startswith("```") and text.endswith("```"):
        text = text[3:-3].strip()
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("The final survey must be one JSON object.")
    return value


def citations(value):
    """Recognize citations recursively, leaving semantic schema to the resources."""
    found = []
    if isinstance(value, dict):
        if "path" in value and any(key in value for key in ("start_line", "line_start", "line")):
            found.append(value)
        for child in value.values():
            found.extend(citations(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(citations(child))
    return found


def validate_source_evidence(form, identity, inventory, file_reader):
    """Verify provenance and exact cited lines; does not prove SDG interpretation."""
    errors, verified, behavior_checks = [], [], []
    repository = form.get("repository", {})
    try:
        reported = repository_identity(repository.get("url", ""))
        if reported["key"] != identity["key"]:
            errors.append("Survey repository URL differs from the assigned repository.")
    except ValueError as error:
        errors.append(str(error))
    if repository.get("commit") != inventory.get("commit"):
        errors.append("Survey commit differs from the inspected guest HEAD commit.")
    paths = set(inventory.get("tracked_paths", []))
    for number, citation in enumerate(citations(form)):
        label = f"citation {number + 1}"
        try:
            path = safe_source_path(citation["path"])
            if path not in paths:
                raise ValueError("Cited file is absent from the tracked tree: " + path)
            start = citation.get("start_line", citation.get("line_start", citation.get("line")))
            end = citation.get("end_line", citation.get("line_end", start))
            if isinstance(start, bool) or isinstance(end, bool) or not isinstance(start, int) or not isinstance(end, int):
                raise ValueError("Citation line numbers must be integers.")
            if start < 1 or end < start or end - start > 200:
                raise ValueError("Citation line range must be positive, ordered, and at most 201 lines.")
            contents = file_reader(path)
            lines = contents.splitlines()
            if end > len(lines):
                raise ValueError("Citation line range exceeds the actual file.")
            excerpt = "\n".join(lines[start - 1:end])
            quote = citation.get("quote")
            if not isinstance(quote, str) or not quote.strip():
                raise ValueError("Each citation needs a nonempty exact quote.")
            if quote not in excerpt:
                raise ValueError("Citation quote is absent from the stated source lines.")
            verified.append({"path": path, "start_line": start, "end_line": end,
                             "quote": quote, "source_excerpt": excerpt,
                             "file_sha256": hashlib.sha256(contents.encode()).hexdigest()})
            if PurePosixPath(path).suffix.lower() in CODE_SUFFIXES:
                behavior_checks.append({'evidence_id': citation.get('id'), 'path': path,
                    'start_line': start, 'end_line': end,
                    **behavior_evidence(path, quote, source_text=contents, start_line=start, end_line=end)})
        except (ValueError, OSError, UnicodeError) as error:
            errors.append(label + ": " + str(error))
    if not verified:
        errors.append("No usable source citation was supplied; assessment remains unavailable.")
    if any(PurePosixPath(path).suffix.lower() in CODE_SUFFIXES for path in paths) and not any(
            check.get('contextual') and check['status'] == 'behavior_observed' for check in behavior_checks):
        errors.append('No exact code quotation establishes an implementation operation in its full pinned source context; docstrings, comments, class fields and signatures do not establish handling behavior.')
    return {"valid": not errors, "errors": errors, "verified_citations": verified,
            'source_behavior_checks': behavior_checks,
            "scope": "Schema and source provenance checks do not validate the SDG interpretation."}


def resource_schema_check(form, resource_dir):
    """Prefer the resource validator; JSON Schema dependency is optional at import."""
    directory = Path(resource_dir)
    validator_path = directory / "validate.py"
    if validator_path.exists():
        spec = importlib.util.spec_from_file_location("assessment_resource_validator", validator_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for name in ("validate_assessment", "validate_survey", "validate"):
            function = getattr(module, name, None)
            if function:
                result = function(form)
                if result is None or result is True:
                    return []
                if isinstance(result, dict):
                    return result.get("errors", [])
                if isinstance(result, list):
                    return result
                if result is False:
                    return ["Resource schema validation failed."]
                raise TypeError("Unexpected resource validator return type.")
    schema_paths = list(directory.glob("*schema*.json"))
    if len(schema_paths) != 1:
        raise RuntimeError("Exactly one final-survey schema is required in the resource directory.")
    import jsonschema
    return [error.message for error in jsonschema.Draft202012Validator(
        json.loads(schema_paths[0].read_text())).iter_errors(form)]


def resource_shape_check(form, resource_dir):
    """Check structure separately from resource consistency/source rules.

    A structurally complete form can safely receive all independent feedback in
    one pass. Never classify structural errors using their message wording.
    """
    directory = Path(resource_dir)
    validator_path = directory / 'validate.py'
    if validator_path.exists():
        spec = importlib.util.spec_from_file_location('assessment_resource_shape_validator', validator_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        function = getattr(module, 'validate_assessment_shape', None)
        if function is not None:
            result = function(form)
            if not isinstance(result, list):
                raise TypeError('Structural resource validator must return an error list.')
            return result
    schema_paths = list(directory.glob('*schema*.json'))
    if len(schema_paths) != 1:
        raise RuntimeError('Exactly one final-survey schema is required in the resource directory.')
    import jsonschema
    return [error.message for error in jsonschema.Draft202012Validator(
        json.loads(schema_paths[0].read_text())).iter_errors(form)]
