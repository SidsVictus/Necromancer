Loose helpers that are not part of the necromancer package.

checks/   One-off scripts that poke a live service to see if a key or a
          rate limit is working. They make real API calls and can spend
          quota, which is why they are not named test_*.py and are not run
          by pytest.
reports/  Scripts that produced the Word reports and the pipeline diagram
          under docs/.
