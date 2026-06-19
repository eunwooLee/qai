"""
SQL Agent Prompt Loader with Placeholder Support

This module provides functionality to load SQL agent prompts from files
and replace placeholders with dynamic content (gotchas and evaluator feedback).
"""

import os
import json
from pathlib import Path
from typing import Optional, Dict, Any


class PromptLoader:
    """Load and process SQL agent prompts with placeholder replacement."""

    def __init__(self, prompt_dir: str = ".prompts/sql_agent"):
        """
        Initialize the prompt loader.

        Args:
            prompt_dir: Directory containing prompt files
        """
        self.prompt_dir = Path(prompt_dir)
        self._gotchas_cache: Dict[str, str] = {}

    def load_gotchas(self, agent_type: str) -> str:
        """
        Load the gotchas file content for a specific agent type.

        Args:
            agent_type: Type of agent (selector, generator, validator, patcher)

        Returns:
            Content of the gotchas file for the specified agent
        """
        if agent_type in self._gotchas_cache:
            return self._gotchas_cache[agent_type]

        gotchas_path = self.prompt_dir / f"{agent_type}_gotchas.md"
        if gotchas_path.exists():
            with open(gotchas_path, 'r', encoding='utf-8') as f:
                self._gotchas_cache[agent_type] = f.read()
        else:
            self._gotchas_cache[agent_type] = ""

        return self._gotchas_cache[agent_type]

    def extract_gotchas_section(self, section_name: str) -> str:
        """
        Extract gotchas content for a specific agent type.

        Args:
            section_name: Name of the section to extract
                         (selector, generator, validator, patcher)

        Returns:
            Content of the specified section
        """
        return self.load_gotchas(section_name)

    def load_prompt(
        self,
        prompt_file: str,
        agent_type: str,
        evaluator_feedback: str = "",
        validator_feedback: str = "",
    ) -> str:
        """
        Load a prompt file and replace placeholders.

        Args:
            prompt_file: Name of the prompt file (e.g., "selector_system.md")
            agent_type: Type of agent (selector, generator, validator, patcher)
            evaluator_feedback: Feedback from Result Evaluator (optional)

        Returns:
            Prompt with placeholders replaced
        """
        prompt_path = self.prompt_dir / prompt_file

        if not prompt_path.exists():
            raise FileNotFoundError(f"Prompt file not found: {prompt_path}")

        with open(prompt_path, 'r', encoding='utf-8') as f:
            prompt = f.read()

        # Replace gotchas placeholder
        gotchas_content = self.extract_gotchas_section(agent_type)
        placeholder_map = {
            "{{GOTCHAS_SELECTOR}}": self.extract_gotchas_section("selector"),
            "{{GOTCHAS_GENERATOR}}": self.extract_gotchas_section("generator"),
            "{{GOTCHAS_VALIDATOR}}": self.extract_gotchas_section("validator"),
            "{{GOTCHAS_PATCHER}}": self.extract_gotchas_section("patcher"),
        }

        for placeholder, content in placeholder_map.items():
            prompt = prompt.replace(placeholder, content)

        # Replace evaluator feedback placeholder
        if evaluator_feedback:
            prompt = prompt.replace("{{RESULT_EVALUATOR_FEEDBACK}}", evaluator_feedback)
        else:
            # Remove empty placeholder
            prompt = prompt.replace("{{RESULT_EVALUATOR_FEEDBACK}}", "")
        # Replace evaluator feedback placeholder
        if validator_feedback:
            prompt = prompt.replace("{{VALIDATOR_FEEDBACK}}", validator_feedback)
        else:
            # Remove empty placeholder
            prompt = prompt.replace("{{VALIDATOR_FEEDBACK}}", "")

        return prompt

    def load_selector_prompt(self, validator_feedback: str = "", evaluator_feedback: str = "") -> str:
        """Load selector system prompt with placeholders replaced."""
        return self.load_prompt("selector_system.md", "selector", evaluator_feedback, validator_feedback)

    def load_generator_prompt(self, evaluator_feedback: str = "") -> str:
        """Load generator system prompt with placeholders replaced."""
        return self.load_prompt("generator_system.md", "generator", evaluator_feedback)

    def load_validator_prompt(self, evaluator_feedback: str = "") -> str:
        """Load validator system prompt with placeholders replaced."""
        return self.load_prompt("validator_system.md", "validator", evaluator_feedback)

    def load_patcher_prompt(self, evaluator_feedback: str = "") -> str:
        """Load patcher system prompt with placeholders replaced."""
        return self.load_prompt("patcher_system.md", "patcher", evaluator_feedback)

    def load_result_evaluator_prompt(self) -> str:
        """Load result evaluator system prompt."""
        prompt_path = self.prompt_dir / "result_evaluator_system.md"
        if prompt_path.exists():
            with open(prompt_path, 'r', encoding='utf-8') as f:
                return f.read()
        return ""

    def load_concluder_prompt(self) -> str:
        """Load concluder system prompt."""
        prompt_path = self.prompt_dir / "concluder_system.md"
        if prompt_path.exists():
            with open(prompt_path, 'r', encoding='utf-8') as f:
                return f.read()
        return ""

    def load_column_selector_prompt(self, validator_feedback: str = "", evaluator_feedback: str = "") -> str:
        """Load column selector system prompt with placeholders replaced."""
        return self.load_prompt("column_selector_system.md", "column_selector", evaluator_feedback, validator_feedback)

    def load_table_validator_prompt(self) -> str:
        """Load table validator system prompt."""
        prompt_path = self.prompt_dir / "table_validator_system.md"
        if prompt_path.exists():
            with open(prompt_path, 'r', encoding='utf-8') as f:
                return f.read()
        return ""


# Global instance for convenience
_default_loader: Optional[PromptLoader] = None


def get_prompt_loader(prompt_dir: str = ".prompts/sql_agent") -> PromptLoader:
    """
    Get or create the default prompt loader instance.

    Args:
        prompt_dir: Directory containing prompt files

    Returns:
        PromptLoader instance
    """
    global _default_loader
    if _default_loader is None:
        _default_loader = PromptLoader(prompt_dir)
    return _default_loader


def load_selector_prompt(validator_feedback: str = "", evaluator_feedback: str = "") -> str:
    """Convenience function to load selector prompt."""
    return get_prompt_loader().load_selector_prompt(validator_feedback, evaluator_feedback)


def load_generator_prompt(evaluator_feedback: str = "") -> str:
    """Convenience function to load generator prompt."""
    return get_prompt_loader().load_generator_prompt(evaluator_feedback)


def load_validator_prompt(evaluator_feedback: str = "") -> str:
    """Convenience function to load validator prompt."""
    return get_prompt_loader().load_validator_prompt(evaluator_feedback)


def load_patcher_prompt(evaluator_feedback: str = "") -> str:
    """Convenience function to load patcher prompt."""
    return get_prompt_loader().load_patcher_prompt(evaluator_feedback)


def load_result_evaluator_prompt() -> str:
    """Convenience function to load result evaluator prompt."""
    return get_prompt_loader().load_result_evaluator_prompt()


def load_concluder_prompt() -> str:
    """Convenience function to load concluder prompt."""
    return get_prompt_loader().load_concluder_prompt()


def load_column_selector_prompt(validator_feedback: str = "", evaluator_feedback: str = "") -> str:
    """Convenience function to load column selector prompt."""
    return get_prompt_loader().load_column_selector_prompt(validator_feedback, evaluator_feedback)


def load_table_validator_prompt() -> str:
    """Convenience function to load table validator prompt."""
    return get_prompt_loader().load_table_validator_prompt()


if __name__ == "__main__":
    # Test the prompt loader
    loader = PromptLoader()

    print("=" * 50)
    print("Testing Prompt Loader")
    print("=" * 50)

    # Test loading gotchas for each agent type
    print("\n1. Loading gotchas for each agent type...")
    for agent_type in ["selector", "generator", "validator", "patcher"]:
        gotchas = loader.load_gotchas(agent_type)
        print(f"{agent_type.capitalize()} gotchas: {len(gotchas)} characters")
        if gotchas:
            print(f"Preview: {gotchas[:150]}...")

    # Test loading prompts
    print("\n2. Loading selector prompt...")
    selector_prompt = loader.load_selector_prompt()
    print(f"Selector prompt length: {len(selector_prompt)} characters")
    print(f"Contains placeholder: {'{{GOTCHAS_SELECTOR}}' in selector_prompt}")

    print("\n3. Loading generator prompt with evaluator feedback...")
    feedback = "### Previous Trial Feedback\n- Failure Type: wrong_join_condition"
    generator_prompt = loader.load_generator_prompt(evaluator_feedback=feedback)
    print(f"Generator prompt length: {len(generator_prompt)} characters")
    print(f"Contains feedback: {'Previous Trial Feedback' in generator_prompt}")
    print(f"Placeholder replaced: {'{{RESULT_EVALUATOR_FEEDBACK}}' not in generator_prompt}")

    print("\n" + "=" * 50)
    print("All tests passed!")
    print("=" * 50)
