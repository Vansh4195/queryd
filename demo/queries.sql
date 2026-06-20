-- queryd showcase queries.
-- These are run by demo/demo.py and ALSO graded against sqlite3 by
-- tests/test_oracle.py, so every one returns the same result as SQLite.

-- 1. Filtered scan: well-paid employees.
SELECT name, salary, city FROM employees WHERE salary > 80000 ORDER BY salary DESC;

-- 2. Arithmetic projection: annual -> monthly pay, with an alias.
SELECT name, salary / 12 AS monthly_pay FROM employees WHERE city = 'Austin' ORDER BY monthly_pay DESC LIMIT 5;

-- 3. Boolean predicate with AND / OR / comparison precedence.
SELECT name, age, salary FROM employees WHERE age < 35 AND salary > 70000 OR age > 50 ORDER BY name;

-- 4. Inner join: each employee with their department name.
SELECT e.name AS employee, d.name AS department, e.salary
FROM employees e JOIN departments d ON e.dept_id = d.id
ORDER BY e.salary DESC LIMIT 8;

-- 5. GROUP BY with COUNT and AVG.
SELECT d.name AS department, COUNT(*) AS headcount, AVG(e.salary) AS avg_salary
FROM employees e JOIN departments d ON e.dept_id = d.id
GROUP BY d.name
ORDER BY avg_salary DESC;

-- 6. GROUP BY + HAVING: departments with at least 3 people.
SELECT d.name AS department, COUNT(*) AS headcount
FROM employees e JOIN departments d ON e.dept_id = d.id
GROUP BY d.name
HAVING COUNT(*) >= 3
ORDER BY headcount DESC;

-- 7. Global aggregates (no GROUP BY).
SELECT COUNT(*) AS n, MIN(salary) AS lowest, MAX(salary) AS highest, AVG(salary) AS avg_salary FROM employees;

-- 8. Aggregate over a join: total sales per region.
SELECT s.region AS region, COUNT(*) AS deals, SUM(s.amount) AS total_sales
FROM sales s
GROUP BY s.region
ORDER BY total_sales DESC;

-- 9. Three-way-ish: top sellers by total amount, joined to employee names.
SELECT e.name AS seller, SUM(s.amount) AS total
FROM sales s JOIN employees e ON s.emp_id = e.id
GROUP BY e.name
HAVING SUM(s.amount) > 20000
ORDER BY total DESC;

-- 10. Group by a city, count and average age.
SELECT city, COUNT(*) AS people, AVG(age) AS avg_age
FROM employees
GROUP BY city
ORDER BY people DESC, city ASC;
