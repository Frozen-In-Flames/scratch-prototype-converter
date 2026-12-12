// Minimal UnityEngine API stub for syntax and type checking generated
// templates outside the Unity editor. This is NOT Unity: it proves the
// generated C# compiles against the API surface it uses, nothing more.
using System;
using System.Collections;

namespace UnityEngine
{
    public class Object
    {
        public static T Instantiate<T>(T original, Transform parent) where T : Object => original;
        public static void Destroy(Object obj) { }
    }
    public class Component : Object
    {
        public GameObject gameObject => new GameObject();
        public Transform transform => new Transform();
        public T GetComponent<T>() where T : class => null;
    }
    public class Behaviour : Component { }
    public class MonoBehaviour : Behaviour
    {
        public Coroutine StartCoroutine(IEnumerator routine) => new Coroutine();
    }
    public class Coroutine : Object { }
    public class GameObject : Object
    {
        public void SetActive(bool value) { }
        public T GetComponent<T>() where T : class => null;
    }
    public class Transform : Component
    {
        public Vector3 position;
        public Vector3 localScale;
        public Quaternion rotation;
        public Transform parent => null;
    }
    public struct Vector3
    {
        public float x, y, z;
        public Vector3(float x, float y, float z) { this.x = x; this.y = y; this.z = z; }
    }
    public struct Quaternion
    {
        public static Quaternion Euler(float x, float y, float z) => new Quaternion();
    }
    public struct Color
    {
        public static Color blue => new Color();
    }
    public static class ColorUtility
    {
        public static bool TryParseHtmlString(string html, out Color color)
        { color = new Color(); return true; }
    }
    public class Sprite : Object { }
    public class SpriteRenderer : Component { public Sprite sprite; }
    public class WaitForSeconds
    {
        public WaitForSeconds(float seconds) { }
    }
    public static class Time
    {
        public static float time => 0f;
        public static float timeScale = 1f;
    }
    public static class Screen
    {
        public static int width => 960;
        public static int height => 720;
    }
    public struct Vector2 { public float x, y; }
    public enum KeyCode
    {
        Space, UpArrow, DownArrow, LeftArrow, RightArrow,
        A, B, C, D, E, F, G, H, I, J, K, L, M,
        N, O, P, Q, R, S, T, U, V, W, X, Y, Z
    }
    public static class Input
    {
        public static Vector2 mousePosition => new Vector2();
        public static bool GetMouseButton(int button) => false;
        public static bool GetKey(KeyCode key) => false;
    }
    public static class Random
    {
        public static float Range(float min, float max) => min;
    }
}
