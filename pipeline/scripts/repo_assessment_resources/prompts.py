"""Free repository investigation; model-owned inspection and assessment."""
import json
import shlex
from pathlib import Path
ROOT = Path(__file__).resolve().parent
# Preserve the October evidence-first prompt verbatim for reproducibility.
STRATEGIES = {
    'baseline': 'Investigate the repository in the order you find most useful.',
    'evidence_first': 'Establish facts before choosing a label.',
    'target_first': 'Read the official SDG targets first, then look for repository evidence for and against each candidate.',
}
VARIANTS = tuple(STRATEGIES)


def render_prompt(url, variant='evidence_first', commit=None,
                  repo_dir='/home/agent/workspace/repo',
                  resource_dir='/home/agent/workspace/assessment-resources'):
    if variant not in VARIANTS:
        raise ValueError('Unknown prompt variant: '+variant)
    identity = {'url': url, 'commit': commit, 'repo_dir': repo_dir, 'resource_dir': resource_dir}
    clone = 'git clone --depth 1 -- '+shlex.quote(url)+' '+shlex.quote(repo_dir)
    guide = (ROOT / 'sdg-guide.txt').read_text().replace(
        '/home/agent/workspace/assessment-resources/validate.py',
        shlex.quote(resource_dir + '/validate.py'))
    task = (
        'Here is your repository. Investigate it using the VM tools and decide whether it is '
        'OSS4SG and which of the 17 SDGs it relates to. You decide which files, documentation, '
        'code, tests or project checks are useful, how to investigate, and when you have enough '
        'information. Clone it into repo_dir; this is one example command, not a checklist:\n'+clone+
        "\nIf a commit is supplied, use that revision. Work on the assigned project.\n\nInvestigate what this repository actually does, who it serves, and why its authors created it. "+STRATEGIES[variant]+"\n\nStart from NO for OSS4SG. Change to YES only when source evidence clearly establishes a deliberate social or environmental purpose and a direct mechanism for serving it. Ordinary usefulness, free distribution, popularity, technical innovation, privacy/security features or an accessibility API alone are insufficient.\n\nFor each decisive claim, provide the observed source passage and path/URL. Separate what the author says from your interpretation. Do not invent beneficiaries, outcomes or missions. Do not attribute a company's mission, an author's biography or a provider's promises to this project without a direct connection.\n\nGenuine educational, privacy, security, accessibility and documented historical/secondary purposes can qualify. They need not be the primary/current purpose, use social-good vocabulary, target a disadvantaged group or demonstrate measured impact. The qualifying purpose must still be clear from the evidence.\n\nRead relevant purpose, usage and history documentation. Do not claim failed reads succeeded. After a command timeout, do not repeat equivalent commands; record the gap and use another source. Use noninteractive Git commands.\n\nReturn a concise factual account, the strongest ordinary-utility explanation, the strongest supported social-purpose explanation, and your binary judgment. If YES depends on an invented link or several speculative steps, choose NO. Explain uncertainty without treating missing information as proof that beneficial intent cannot exist.\n\nAssess all 17 SDGs independently using observed functional or intended connections and official target definitions. OSS4SG NO does not automatically make every SDG NO. Preserve the existing output format.\n\n\nYour first answer is a draft. A follow-up asks you to review it; both answers and captured observations go to five voters. Ordinary text or JSON is accepted at these stages.\n\nRepository identity:\n"+json.dumps(identity, ensure_ascii=False)+
        '\nSDG explanation guide:\n'+guide+
        '\nThe full official target definitions are available in '+resource_dir+'/sdg_targets.json. '
        'Use them if helpful. No external verification gate decides whether your evidence is sufficient.')
    return {'system': (ROOT/'system.txt').read_text(), 'task': task}


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser();parser.add_argument('url');parser.add_argument('--commit')
    parser.add_argument('--variant', choices=VARIANTS, default='evidence_first')
    args = parser.parse_args()
    print(json.dumps(render_prompt(args.url, args.variant, args.commit), indent=2))
